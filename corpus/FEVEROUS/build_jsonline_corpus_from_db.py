import argparse
import json
import os
import random
import re
import threading
# from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import ProcessPoolExecutor, as_completed

import chonkie
from feverous_db import FeverousDB
from tqdm import tqdm
from utils.wiki_page import WikiPage

chunker = chonkie.TokenChunker(tokenizer="word", chunk_size=100)


def element_chunker(page, max_words=100, sentence_only=False):
    """
    Yield chunks in the original order. A <table_x> element is kept whole;
    if it alone exceeds `max_words`, we let the chunk exceed the limit rather
    than cut the table.
    """
    chunker.chunk_size = max_words
    
    encode = chunker.tokenizer.encode
    decode = chunker.tokenizer.decode
    all_chunks = []
    accumulate_words = ""
    all_elements = []
    for elem_id in page.page_order:
        # print(elem_id)
        if not elem_id.startswith('sentence_') and sentence_only:
            if random.random() < 0.01:
                print(f"Skipping {elem_id} because it's not a sentence")
            continue
        elem_txt = str(page.get_element_by_id(elem_id)).strip()
        all_elements.append(elem_txt)
        # print(elem_txt)
        w = chunker.tokenizer.count_tokens(elem_txt)
        if elem_id.startswith("table_"):
            if accumulate_words:
                all_chunks.extend([str(i) for i in chunker.chunk(accumulate_words)])
                accumulate_words = ""
            all_chunks.append(elem_txt)
        else:
            accumulate_words += f' {elem_txt}'
    if accumulate_words:
        all_chunks.extend([str(i) for i in chunker.chunk(accumulate_words)])
    
    if len(all_chunks) == 0:
        return []

    # Handle merging chunks
    left_idx = 0
    cur_idx = 0
    cur_chunk = all_chunks[0]
    final_chunks = []
    while cur_idx + 1 < len(all_chunks):
        if len(encode(cur_chunk)) + len(encode(all_chunks[cur_idx + 1])) <= max_words:
            cur_chunk += f' {all_chunks[cur_idx + 1]}'
            cur_idx += 1
        else:
            final_chunks.append(cur_chunk)
            # print(f"Added {len(encode(cur_chunk))} tokens")
            cur_chunk = all_chunks[cur_idx + 1]
            cur_idx += 1
    if cur_chunk not in final_chunks:
        final_chunks.append(cur_chunk)
        # print(f"Added {len(encode(cur_chunk))} tokens")
    
    
    # validate
    all_strings = ' '.join(final_chunks)
    # print(all_strings)
    for e in all_elements:
        assert e in all_strings, f"Element {e} not found in final chunks"

    return final_chunks


def build_corpus_parallel(db_path: str, save_path: str, chunk_size: int, num_workers: int, sentence_only: bool):
    """Parallelly build jsonlines corpus from db."""
    db_main = FeverousDB(db_path)
    doc_ids = db_main.get_doc_ids()



    def _process_single_doc(doc_id: str, chunk_size: int, sentence_only: bool):
        """Worker thread: process single wiki page and return serialized jsonlines string."""
        # Each thread opens a separate database connection to avoid SQLite connection thread-safety issues
        # db = FeverousDB(db_path)
        page_json = db_main.get_doc_json(doc_id)
        wiki_page = WikiPage(doc_id, page_json)
        title = wiki_page.get_title_content()

        lines = []
        for i, chunk in enumerate(element_chunker(wiki_page, max_words=chunk_size, sentence_only=sentence_only)):
            rec = {"id": f"{doc_id}#{i}", "contents": f"{title}\n{chunk}"}
            # directly convert to json string, reduce the burden of the main thread
            lines.append(json.dumps(rec))
        return "\n".join(lines)

    # When writing to file, we need to add a lock to prevent multiple threads from writing at the same time
    write_lock = threading.Lock()
    if num_workers > 1:
        with ProcessPoolExecutor(max_workers=num_workers) as executor, \
            open(save_path, "w", encoding="utf-8") as f, \
                tqdm(total=len(doc_ids), desc="Processing") as pbar:
            # Submit all tasks
            future2doc = {executor.submit(_process_single_doc, doc_id, chunk_size, sentence_only): doc_id for doc_id in doc_ids}

            # Write results in the order of completion
            for future in as_completed(future2doc):
                try:
                    result_str = future.result()
                    with write_lock:
                        f.write(result_str + "\n")
                except Exception as e:
                    doc_id = future2doc[future]
                    print(f"[Error] Failed on {doc_id}: {e}")
                finally:
                    pbar.update(1)
    else:
        with open(save_path, "w", encoding="utf-8") as f:
            for doc_id in tqdm(doc_ids):
                result_str = _process_single_doc(doc_id, chunk_size, sentence_only)
                f.write(result_str + "\n")

    print(f"Successfully processed {len(doc_ids)} wiki pages → {save_path}")



if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--db_path', type=str, required=True,
                        help='Path to sqlite db holding document texts')
    parser.add_argument('--save_path', type=str, required=True, 
                        help='Path to save jsonline corpus')
    parser.add_argument('--chunk_size', type=int, default=100,
                        help='Chunk size for tokenization')
    parser.add_argument('--num_workers', type=int, default=1,
                        help='Number of workers for parallel processing')
    parser.add_argument('--sentence_only', action='store_true',
                        help='Only process sentences')
    args = parser.parse_args()
    
    build_corpus_parallel(args.db_path, args.save_path, args.chunk_size, args.num_workers, args.sentence_only)