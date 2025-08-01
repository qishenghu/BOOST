## BOOST

### Retrieval Corpus

The `corpus` directory contains scripts used to process the corpora. To set up the corpus, first download the corresponding Wikipedia dumps for each dataset. We provide processing scripts for each dataset under:

- `corpus/HOVER/corpus_process.sh`
- `corpus/FEVEROUS/corpus_process.sh`

### Retrieval Service

Our retrieval service setup is adapted from the [FlashRAG](https://github.com/RUC-NLPIR/FlashRAG?tab=readme-ov-file#index) project. Once the corpus has been processed into a `.jsonl` file, use the script at `retrieval/build_index.sh` to build the BM25 index.

After the index is built, you can start the retrieval service using `retrieval/host.sh`. We also provide configuration examples in the `retrieval/rag_serving` directory, demonstrating how to set up a BM25 retriever with a BGE reranker.


### Experiments

We provide our experimental results and data in a zip file `data.zip`. In each sub-folder of the experimental setting, we provide the refined prompt in `prompt.json`, the output file in `outputs.json` and the evaluation metric file in `metric.json`.

To run training (boostrapping) experiment, for example BOOST_fs on HOVER-3hops, you can execute the following script:
```
python train_main.py \
    --dataset_name hover-3hops \
    --model_name gpt-4.1-mini \
    --search_url 127.0.0.1:8000 \
    --suffix boost_fewshot \
    --use_fewshot
```


### Inference

To run inference on data containing a claim field, you can use the following commands:

```
LOCAL_PROMPT_PATH=...

python infer.py \
    --input_file [input file path] \
    --local_prompt_path $LOCAL_PROMPT_PATH
```

or run the vanilla setting of BOOST:

```
python infer.py \
    --input_file [input file path]
```