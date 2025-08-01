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

from pipeline import BoostChecker
from prompts import (ONESHOT_PROMPT_TEMPLATE,
                     default_system_prompt,
                     default_system_prompt_with_insights,
                     default_system_prompt_with_insights_and_fewshot)
from tqdm import tqdm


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
    parser.add_argument('--input_file', type=str)
    parser.add_argument('--output_path', type=str, default='../exp_results')
    parser.add_argument('--model_name', type=str, default='gpt-4.1-mini')
    parser.add_argument('--num_retrieved', type=int, default=50)
    parser.add_argument('--search_url', type=str, default='http://127.0.0.1:8000')
    parser.add_argument('--suffix', type=str, default='boost_infer')
    parser.add_argument('--temperature', type=float, default=0.1)
    parser.add_argument('--local_prompt_path', type=str, default='')
    return parser.parse_args()



if __name__ == '__main__':
    args = parse_args()

    input_file = args.input_file

    output_path = os.path.join(args.output_path, args.suffix)
    os.makedirs(output_path, exist_ok=True)

    # Load data
    test_data = json.load(open(input_file, 'r'))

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


    if args.local_prompt_path != "":
        with open(args.local_prompt_path, 'r') as f:
            local_prompt = json.load(f)
        checker.reasoning_guidelines = local_prompt['reasoning_guidelines']
        checker.program_guidelines = local_prompt['program_guidelines']
        if 'fewshot_examples_str' in local_prompt:
            checker.fewshot_examples_str = local_prompt['fewshot_examples_str']

    claims = [item['claim'] for item in test_data]
    outputs = checker.batch_forward(claims)
    with open(os.path.join(output_path, 'outputs.json'), 'w') as f:
        json.dump(outputs, f, indent=4)