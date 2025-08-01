python -m flashrag.retriever.index_builder \
  --retrieval_method bm25 \
  --corpus_path "jsonl corpus path" \
  --save_dir "bm25 index path" \
  --bm25_backend pyserini
