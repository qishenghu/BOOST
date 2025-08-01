import argparse
import json
import logging
import os
import random
import sys
import time
import warnings
from pprint import pprint
from typing import List

import autogen
from refiner import AutoRefiner
from pipeline import BoostChecker
from prompts import (ABSTRACTION_PROMPT_TEMPLATE,
                     CRITIQUES_PROMPT_NEGATIVE_TEMPLATE,
                     CRITIQUES_PROMPT_POSITIVE_TEMPLATE,
                     MERGING_PROMPT_TEMPLATE, ONESHOT_PROMPT_TEMPLATE,
                     default_system_prompt,
                     default_system_prompt_with_insights,
                     default_system_prompt_with_insights_and_fewshot)
from sklearn.metrics import (accuracy_score, balanced_accuracy_score, f1_score,
                             precision_score, recall_score)
from tqdm import tqdm

from data import DATA_MAPPING

label_mapping = {
    'supported': True,
    'unsupported': False,
}


def format_one_example(claim, reasoning, program_code):
    prompt = ONESHOT_PROMPT_TEMPLATE.format(
        claim=claim,
        reasoning=reasoning,
        program_code=program_code
    ).strip()
    return prompt


def format_fewshot_examples(claims, reasonings, program_codes, fewshot_num=3, sample_count=3):
    assert len(claims) == len(reasonings) == len(program_codes)
    sampled_indices = []
    for _ in range(sample_count):
        sampled_inx = random.sample(range(len(claims)), fewshot_num)
        random.shuffle(sampled_inx)
        sampled_indices.append(sampled_inx)

    examples_strs = []
    for indices in sampled_indices:
        examples = []
        for i in indices:
            examples.append(format_one_example(claims[i], reasonings[i], program_codes[i]))
        examples_str = '\n---\n'.join(examples)
        examples_strs.append(examples_str)
    return examples_strs



def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dataset_name', type=str, choices=list(DATA_MAPPING.keys()))
    parser.add_argument('--output_path', type=str, default='../exp_results')
    parser.add_argument('--model_name', type=str, default='gpt-4.1-mini')
    parser.add_argument('--refiner_llm', type=str, default='gpt-4.1')
    parser.add_argument('--num_retrieved', type=int, default=50)
    parser.add_argument('--search_url', type=str, default='http://127.0.0.1:8000')
    parser.add_argument('--suffix', type=str, default='boost_fewshot')
    parser.add_argument('--temperature', type=float, default=0)
    parser.add_argument('--batch_size', type=int, default=10)
    parser.add_argument('--local_prompt_path', type=str, default='')
    parser.add_argument('--eval_only', action='store_true')
    parser.add_argument('--use_fewshot', action='store_true')
    parser.add_argument('--fewshot_num', type=int, default=3)
    parser.add_argument('--sample_count', type=int, default=3)
    return parser.parse_args()


def evaluate(checker, data):
    input_list = [item['claim'] for item in data]
    label_list = [label_mapping[item['label']] if type(item['label']) == str else item['label'] for item in data]
    output_list = checker.batch_forward(input_list)
    pred_list = [output['final_prediction'] for output in output_list]
    for idx, (label, output_item) in enumerate(zip(label_list, output_list)):
        output_list[idx]['label'] = label
    
    metrics = {
        'f1': f1_score(label_list, pred_list, average='macro'),
        'balanced_accuracy': balanced_accuracy_score(label_list, pred_list),
        'recall': recall_score(label_list, pred_list, average='macro'),
        'precision': precision_score(label_list, pred_list, average='macro'),
        'accuracy': accuracy_score(label_list, pred_list),
    }
    return metrics, output_list



if __name__ == '__main__':
    args = parse_args()

    dataset_name = args.dataset_name
    dataset_path = DATA_MAPPING[dataset_name]

    output_path = os.path.join(args.output_path, args.dataset_name, args.suffix)
    os.makedirs(output_path, exist_ok=True)

    # Load data
    test_data = json.load(open(dataset_path['test'], 'r'))
    train_data = json.load(open(dataset_path['train'], 'r'))
    dev_data = json.load(open(dataset_path['dev'], 'r'))

    checker = BoostChecker(
        model_name=args.model_name,
        search_url=args.search_url,
        temperature=args.temperature,
        system_prompt=default_system_prompt,
        system_prompt_with_insights=default_system_prompt_with_insights,
        system_prompt_with_insights_and_fewshot=default_system_prompt_with_insights_and_fewshot,
        num_retrieved=args.num_retrieved,
        verbose=False,
    )


    auto_refiner = AutoRefiner(
        refiner_llm=args.refiner_llm,
        temperature=0.7,
        pos_prompt=CRITIQUES_PROMPT_POSITIVE_TEMPLATE,
        neg_prompt=CRITIQUES_PROMPT_NEGATIVE_TEMPLATE,
        abstraction_prompt=ABSTRACTION_PROMPT_TEMPLATE,
        merging_prompt=MERGING_PROMPT_TEMPLATE,
    )

    if args.local_prompt_path != "":
        with open(args.local_prompt_path, 'r') as f:
            local_prompt = json.load(f)
        checker.reasoning_guidelines = local_prompt['reasoning_guidelines']
        checker.program_guidelines = local_prompt['program_guidelines']
        if 'fewshot_examples_str' in local_prompt:
            checker.fewshot_examples_str = local_prompt['fewshot_examples_str']
    
    if args.eval_only:
        test_metrics, test_outputs = evaluate(checker, test_data)
        with open(os.path.join(output_path, 'metrics.json'), 'w') as f:
            json.dump(test_metrics, f, indent=4)
        with open(os.path.join(output_path, 'outputs.json'), 'w') as f:
            json.dump(test_outputs, f, indent=4)
        sys.exit()

    
    best_score, best_guidelines = 0, {"reasoning_guidelines": checker.reasoning_guidelines, 
                                      "program_guidelines": checker.program_guidelines, 
                                      "fewshot_examples_str": checker.fewshot_examples_str}

    for i in range(0, len(train_data), args.batch_size):
        batch_data = train_data[i:i+args.batch_size]
        batch_claims = [item['claim'] for item in batch_data]
        batch_outputs = checker.batch_forward(batch_claims)
        for idx, (train_item, output_item) in enumerate(zip(batch_data, batch_outputs)):
            assert train_item['claim'] == output_item['claim']
            train_item['label'] = label_mapping[train_item['label']]
            batch_outputs[idx].update(train_item)

        # Generate critiques and guidelines
        batch_critiques = auto_refiner.generate_critique_for_batch(batch_outputs)
        batch_guidelines = auto_refiner.generate_abs_guidelines_for_batch(
            batch_critiques=batch_critiques,
            existing_reasoning_guidelines=checker.reasoning_guidelines,
            existing_program_guidelines=checker.program_guidelines
        )

        # Update guidelines
        checker.reasoning_guidelines = batch_guidelines['reasoning_guidelines']
        checker.program_guidelines = batch_guidelines['program_guidelines']


        if args.use_fewshot:
            checker.fewshot_examples_str = ""
            metrics, batch_outputs = evaluate(checker, batch_data)
            correct_samples = [output for output in batch_outputs if output['label'] == output['final_prediction']]
            incorrect_samples = [output for output in batch_outputs if output['label'] != output['final_prediction']]
            # 2. Create fewshot examples
            sample_pool = correct_samples
            if len(sample_pool) < args.fewshot_num:
                sample_pool.extend(random.sample(incorrect_samples, args.fewshot_num - len(sample_pool)))
            fewshot_examples = format_fewshot_examples(
                claims=[sample['claim'] for sample in sample_pool],
                reasonings=[sample['reasoning_process'] for sample in sample_pool],
                program_codes=[sample['program_code'] for sample in sample_pool],
                fewshot_num=args.fewshot_num,
                sample_count=args.sample_count
            )
            best_in_batch_score = 0.
            best_in_batch_guidelines = {
                "reasoning_guidelines": checker.reasoning_guidelines,
                "program_guidelines": checker.program_guidelines,
                "fewshot_examples_str": ""
            }
            best_in_batch_metrics = {}

            for idx, fewshot_str in tqdm(enumerate(fewshot_examples), desc="Evaluating fewshot examples"):
                checker.fewshot_examples_str = fewshot_str
                metrics, _ = evaluate(checker, dev_data)
                score = metrics['f1']

                if score > best_score:
                    best_score = score
                    best_guidelines = {
                        "reasoning_guidelines": checker.reasoning_guidelines,
                        "program_guidelines": checker.program_guidelines,
                        "fewshot_examples_str": checker.fewshot_examples_str
                    }
                    with open(os.path.join(output_path, 'prompt.json'), 'w') as f:
                        json.dump(best_guidelines, f, indent=4)
                if score > best_in_batch_score:
                    best_in_batch_score = score
                    best_in_batch_guidelines['fewshot_examples_str'] = fewshot_str
                    best_in_batch_metrics = metrics
            
            checker.fewshot_examples_str = best_in_batch_guidelines['fewshot_examples_str']

        else:
            metrics, _ = evaluate(checker, dev_data)
            score = metrics['f1']

            if score > best_score:
                best_score = score
                best_guidelines = {
                    "reasoning_guidelines": checker.reasoning_guidelines,
                    "program_guidelines": checker.program_guidelines
                }
                with open(os.path.join(output_path, 'prompt.json'), 'w') as f:
                    json.dump(best_guidelines, f, indent=4)


    # Load best prompt
    with open(os.path.join(output_path, 'prompt.json'), 'r') as f:
        best_prompt = json.load(f)
    checker.reasoning_guidelines = best_prompt['reasoning_guidelines']
    checker.program_guidelines = best_prompt['program_guidelines']
    if args.use_fewshot and 'fewshot_examples_str' in best_prompt:
        checker.fewshot_examples_str = best_prompt['fewshot_examples_str']
    else:
        checker.fewshot_examples_str = ""
    print(f"Loaded best prompt from {os.path.join(output_path, 'prompt.json')}")

    # Evaluate on test data
    test_metrics, test_outputs = evaluate(checker, test_data)
    logging.info(f"Test metrics: {json.dumps(test_metrics, indent=4)}")
    with open(os.path.join(output_path, 'metrics.json'), 'w') as f:
        json.dump(test_metrics, f, indent=4)
    print(f"Test metrics saved to {os.path.join(output_path, 'metrics.json')}")

    # Save test outputs
    with open(os.path.join(output_path, 'outputs.json'), 'w') as f:
        json.dump(test_outputs, f, indent=4)
    print(f"Test outputs saved to {os.path.join(output_path, 'outputs.json')}")



    