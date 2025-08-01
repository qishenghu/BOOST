# # download hover corpus
mkdir -p ./corpus
cd ./corpus
wget https://nlp.stanford.edu/projects/hotpotqa/enwiki-20171001-pages-meta-current-withlinks-abstracts.tar.bz2
tar -xjvf enwiki-20171001-pages-meta-current-withlinks-abstracts.tar.bz2
rm enwiki-20171001-pages-meta-current-withlinks-abstracts.tar.bz2
cd ..

# build sqlite database from hotpotQA raw corpus
python build_db_for_hotpotQA.py \
    --wiki_dir ./corpus/enwiki-20171001-pages-meta-current-withlinks-abstracts \
    --num-workers 16 \
    --hotpoqa_format \
    --save_path ./corpus/hotpotqa_corpus.db

mkdir -p ./corpus/jsonl_corpus

# build jsonl corpus from sqlite database
python build_jsonline_corpus_from_db.py \
    --db_path ./corpus/hotpotqa_corpus.db \
    --save_path ./corpus/jsonl_corpus/hotpotqa_corpus.jsonl

# chunk jsonl corpus
python corpus_chunking.py \
    --input_path ./corpus/jsonl_corpus/hotpotqa_corpus.jsonl \
    --output_path ./corpus/jsonl_corpus/hotpotqa_corpus_chunked.jsonl \
    --chunk_by word \
    --chunk_size 100