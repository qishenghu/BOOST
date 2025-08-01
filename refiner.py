import json
import os
import random
import time
from functools import wraps
from textwrap import dedent

import requests
import tiktoken
from pipeline import OPENAI_API_BASE, OPENAI_API_KEY, LLMCallable
from prompts import (ABSTRACTION_PROMPT_TEMPLATE,
                     CORRECTNESS_ONLY_ABSTRACTION_PROMPT_TEMPLATE,
                     CORRECTNESS_ONLY_FEWSHOT_REVISING_PROMPT_TEMPLATE,
                     CRITIQUES_PROMPT_NEGATIVE_TEMPLATE,
                     CRITIQUES_PROMPT_POSITIVE_TEMPLATE,
                     GUIDELINES_PROMPT_TEMPLATE, MERGING_PROMPT_TEMPLATE)
from sklearn.metrics import (accuracy_score, balanced_accuracy_score, f1_score,
                             precision_score, recall_score)
from tqdm import tqdm
from utils import retry

label_mapping = {
    'supported': True,
    'unsupported': False,
}

tokenizer = tiktoken.encoding_for_model("gpt-4")

def truncate_retrieved_docs(text, max_tokens):
    tokens = tokenizer.encode(text)
    if len(tokens) > max_tokens:
        return tokenizer.decode(tokens[:max_tokens]) + "..."
    return text

def truncate_evidence_for_trajectory(evidence, max_tokens=256):
    evidence_lst = evidence.split("\n")
    evidence_lst = [truncate_retrieved_docs(e, max_tokens) for e in evidence_lst]
    return "\n".join(evidence_lst)

def extract_block_by_tags(text, start_tag, end_tag):
    start_idx = text.find(start_tag)
    if start_idx == -1:
        return ""
    end_idx = text.find(end_tag, start_idx)
    if end_idx == -1:
        return ""
    return text[start_idx + len(start_tag):end_idx].strip()


def format_trajectory(trajectory):
    trajectory_string = ""
    line_sep = '-'*50
    sep = "    "
    for step_id, func_call in enumerate(trajectory):
        func_step_block = f"### Step {step_id+1}\n"
        func_name = func_call['function']
        if func_name == 'retrieve':
            retrieve_func_template = """
Function: retrieve
Args:
    query: {query}
Return:
    evidence: {retrieved_docs}
"""
            query = func_call['args'][0]
            retrieved_docs = func_call['result']
            func_step_block += retrieve_func_template.format(query=query, retrieved_docs=truncate_evidence_for_trajectory(retrieved_docs.replace("\n", "\n" + sep)).strip())
            trajectory_string += func_step_block + "\n"
        if func_name == 'question':
            question_func_template = """
Function: question
Args:
    question: {question}
    evidence: {evidence}
    format: {format}
Return:
    response: {answer}
"""

            question = func_call['args'][0]
            evidence = func_call['args'][1]
            # format = func_call['args'][2]
            if 'format' in func_call['kwargs']:
                format = func_call['kwargs']['format']
            else:
                format = func_call['args'][2]
            if evidence:
                evidence = truncate_evidence_for_trajectory(evidence.replace("\n", "\n" + sep))
            else:
                evidence = "None"
            answer = func_call['result']
            func_step_block += question_func_template.format(question=question, evidence=evidence, answer=answer, format=format)

            trajectory_string += func_step_block

        if func_name == 'verify':

            verify_func_template = """
Function: verify
Args:
    claim: {claim}
    evidence: {evidence}

Return:
    rationale: {rationale}
    verification: {verification}
"""
            claim = func_call['args'][0]
            evidence = func_call['args'][1]
            if evidence:
                evidence = truncate_evidence_for_trajectory(evidence.replace("\n", "\n" + sep))
            else:
                evidence = "None"
            verification = func_call['result'][0]
            rationale = func_call['result'][1]
            if 'Verification Result:' in rationale:
                rationale = rationale.split('Verification Result:')[0]

            if 'Reasoning:' in rationale:
                rationale = rationale.split('Reasoning:')[1]
            rationale = rationale.strip()
            func_step_block += verify_func_template.format(claim=claim, evidence=evidence, rationale=rationale, verification=verification)
            trajectory_string += func_step_block + "\n"
        trajectory_string += line_sep + "\n"
    return trajectory_string

import re


def extract_reasoning_insights(critique):
    reasoning_insights = re.findall(r'<reasoning-insights>(.*?)</reasoning-insights>', critique, re.DOTALL)
    if len(reasoning_insights) > 0:
        return '\n'.join(reasoning_insights).strip()
    else:
        return ""

def extract_program_insights(critique):
    program_insights = re.findall(r'<program-insights>(.*?)</program-insights>', critique, re.DOTALL)
    if len(program_insights) > 0:
        return '\n'.join(program_insights).strip()
    else:
        return ""


class AutoRefiner(LLMCallable):
    def __init__(self, 
                #  pipeline,
                 refiner_llm: str = "gpt-4.1",
                 seed: int = 42,
                 temperature: float = 0.7,
                 pos_prompt: str = CRITIQUES_PROMPT_POSITIVE_TEMPLATE,
                 neg_prompt: str = CRITIQUES_PROMPT_NEGATIVE_TEMPLATE,
                 abstraction_prompt: str = ABSTRACTION_PROMPT_TEMPLATE,
                 merging_prompt: str = MERGING_PROMPT_TEMPLATE,
                ):
        # self.pipeline = pipeline
        self.history = []
        self.temperature = temperature
        optim_config_list=[
            {
                "model": refiner_llm,
                "api_key": OPENAI_API_KEY,
                "api_type": "openai",
                "base_url": OPENAI_API_BASE,
            }
        ]
        self.refiner_llm = LLMCallable(
            config_list=optim_config_list,
            verbose=False,
            seed=seed,
        )

        self.critique_gen_pos_template = pos_prompt
        self.critique_gen_neg_template = neg_prompt

        self.abstraction_prompt_template = abstraction_prompt
        self.merging_prompt_template = merging_prompt
        self.guidelines_prompt_template = GUIDELINES_PROMPT_TEMPLATE

    def generate_critique_for_one_sample(self, item):
        claim = item['claim']
        evidences = item['evidence']
        if type(evidences) == list:
            evidence_str = '\n'.join(evidences)
        else:
            evidence_str = evidences

        label = item['label']
        if type(label) == str: # label here should be boolean
            label = label_mapping[label]

        prediction = item['final_prediction']

        # from output
        reasoning_process = item['reasoning_process']
        trajectory = item['trajectory']
        program_code = item['program_code']
        trace = format_trajectory(trajectory)

        if label != prediction:
            template = self.critique_gen_neg_template
        else:
            template = self.critique_gen_pos_template

        critique_prompt = template.format(
            claim=claim,
            label=label,
            evidence=evidence_str,
            reasoning=reasoning_process,
            program=program_code,
            trace=trace,
            prediction=prediction
        ).strip()
        result = self.refiner_llm.call_llm(user_prompt=critique_prompt)
        reasoning_insights = extract_reasoning_insights(result)
        program_insights = extract_program_insights(result)

        new_item = item.copy()
        new_item['critique'] = result
        new_item['reasoning_insights'] = reasoning_insights
        new_item['program_insights'] = program_insights
        return new_item
    
    def generate_critique_for_batch(self, batch_data):
        batch_critiques = []
        for item in tqdm(batch_data, desc="Generating critiques"):
            batch_critiques.append(self.generate_critique_for_one_sample(item))
        return batch_critiques
    
    def generate_abs_guidelines_for_batch(self, batch_critiques, existing_reasoning_guidelines="", existing_program_guidelines=""):
        correct_list, error_list = [], []
        for item in batch_critiques:
            label = item['label']
            if type(label) == str: # label here should be boolean
                label = label_mapping[label]
            if label == item['final_prediction']:
                correct_list.append(item)
            else:
                error_list.append(item)

        total_insights = ""
        if len(correct_list) > 0:
            total_insights += "Below are insights from CORRECT claim verification tasks:\n"
            for item in correct_list:
                total_insights += f"Claim: {item['claim']}\n"
                total_insights += f"Reasoning Insights: {item['reasoning_insights']}\n"
                total_insights += f"Program Insights: {item['program_insights']}\n"
                total_insights += "---\n"
            total_insights += "--------------------------------\n"

        if len(error_list) > 0:
            total_insights += "Below are insights from WRONG claim verification tasks:\n"
            for item in error_list:
                total_insights += f"Claim: {item['claim']}\n"
                total_insights += f"Reasoning Insights: {item['reasoning_insights']}\n"
                total_insights += f"Program Insights: {item['program_insights']}\n"
                total_insights += "---\n"

        abstraction_prompt = self.abstraction_prompt_template.format(insights=total_insights).strip()
        abs_result = self.refiner_llm.call_llm(user_prompt=abstraction_prompt)

        add_reasoning_guidelines = extract_block_by_tags(abs_result, '<reasoning-guidelines>', '</reasoning-guidelines>').strip()
        add_program_guidelines = extract_block_by_tags(abs_result, '<program-guidelines>', '</program-guidelines>').strip()

        if existing_reasoning_guidelines == "":
            new_guidelines = {
                "reasoning_guidelines": add_reasoning_guidelines,
                "program_guidelines": add_program_guidelines
            }
        else:
            existing_guidelines = self.guidelines_prompt_template.format(
                reasoning_guidelines=existing_reasoning_guidelines,
                program_guidelines=existing_program_guidelines
            ).strip()
            add_guidelines = self.guidelines_prompt_template.format(
                reasoning_guidelines=add_reasoning_guidelines,
                program_guidelines=add_program_guidelines
            ).strip()
            merge_prompt = self.merging_prompt_template.format(
                existing_guidelines=existing_guidelines,
                new_guidelines=add_guidelines
            ).strip()
            
            merged_res = self.refiner_llm.call_llm(user_prompt=merge_prompt)

            new_reasoning_guidelines = extract_block_by_tags(merged_res, '<reasoning-guidelines>', '</reasoning-guidelines>').strip()
            new_program_guidelines = extract_block_by_tags(merged_res, '<program-guidelines>', '</program-guidelines>').strip()
                
            new_guidelines = {
                "reasoning_guidelines": new_reasoning_guidelines,
                "program_guidelines": new_program_guidelines
            }
        return new_guidelines
            
            
    
        
    def generate_guidelines_for_batch_only_correctness(self, batch_outputs, existing_reasoning_guidelines="", existing_program_guidelines=""):
        print(f"Optimizing guidelines using only correctness information")
        correct_list, error_list = [], []
        for item in batch_outputs:
            label = item['label']
            if type(label) == str: # label here should be boolean
                label = label_mapping[label]
            if label == item['final_prediction']:
                correct_list.append(item)
            else:
                error_list.append(item)

        total_insights = ""
        if len(correct_list) > 0:
            total_insights += "Below are reasoning process and program code from CORRECT claim verification tasks:\n"
            for item in correct_list:
                total_insights += f"Claim: {item['claim']}\n"
                total_insights += f"Reasoning: \n{item['reasoning_process']}\n"
                total_insights += f"Program: \n{item['program_code']}\n"
                total_insights += "---\n"
            total_insights += "--------------------------------\n"

        if len(error_list) > 0:
            total_insights += "Below are reasoning process and program code from WRONG claim verification tasks:\n"
            for item in error_list:
                total_insights += f"Claim: {item['claim']}\n"
                total_insights += f"Reasoning: \n{item['reasoning_process']}\n"
                total_insights += f"Program: \n{item['program_code']}\n"
                total_insights += "---\n"

        correctness_only_optim_prompt = CORRECTNESS_ONLY_ABSTRACTION_PROMPT_TEMPLATE.format(insights=total_insights).strip()
        abs_result = self.refiner_llm.call_llm(user_prompt=correctness_only_optim_prompt)

        add_reasoning_guidelines = extract_block_by_tags(abs_result, '<reasoning-guidelines>', '</reasoning-guidelines>').strip()
        add_program_guidelines = extract_block_by_tags(abs_result, '<program-guidelines>', '</program-guidelines>').strip()

        if existing_reasoning_guidelines == "":
            new_guidelines = {
                "reasoning_guidelines": add_reasoning_guidelines,
                "program_guidelines": add_program_guidelines
            }
        else:
            # Merge with existing guidelines
            existing_guidelines = self.guidelines_prompt_template.format(
                reasoning_guidelines=existing_reasoning_guidelines,
                program_guidelines=existing_program_guidelines
            ).strip()
            add_guidelines = self.guidelines_prompt_template.format(
                reasoning_guidelines=add_reasoning_guidelines,
                program_guidelines=add_program_guidelines
            ).strip()
            merge_prompt = self.merging_prompt_template.format(
                existing_guidelines=existing_guidelines,
                new_guidelines=add_guidelines
            ).strip()
            
            merged_res = self.refiner_llm.call_llm(user_prompt=merge_prompt)

            new_reasoning_guidelines = extract_block_by_tags(merged_res, '<reasoning-guidelines>', '</reasoning-guidelines>').strip()
            new_program_guidelines = extract_block_by_tags(merged_res, '<program-guidelines>', '</program-guidelines>').strip()
                
            new_guidelines = {
                "reasoning_guidelines": new_reasoning_guidelines,
                "program_guidelines": new_program_guidelines
            }
        return new_guidelines
            
    def generate_revised_oneshot_example(self, batch_outputs, claim, reasoning, program):
        print(f"Revising the reasoning and program code for the last input claim")
        correct_list, error_list = [], []
        for item in batch_outputs:
            label = item['label']
            if type(label) == str: # label here should be boolean
                label = label_mapping[label]
            if label == item['final_prediction']:
                correct_list.append(item)
            else:
                error_list.append(item)

        total_insights = ""
        if len(correct_list) > 0:
            total_insights += "Below are reasoning process and program code from CORRECT claim verification tasks:\n"
            for item in correct_list:
                total_insights += f"Claim: {item['claim']}\n"
                total_insights += f"Reasoning: \n{item['reasoning_process']}\n"
                total_insights += f"Program: \n{item['program_code']}\n"
                total_insights += "---\n"
            total_insights += "--------------------------------\n"

        if len(error_list) > 0:
            total_insights += "Below are reasoning process and program code from WRONG claim verification tasks:\n"
            for item in error_list:
                total_insights += f"Claim: {item['claim']}\n"
                total_insights += f"Reasoning: \n{item['reasoning_process']}\n"
                total_insights += f"Program: \n{item['program_code']}\n"
                total_insights += "---\n"

        revised_prompt = CORRECTNESS_ONLY_FEWSHOT_REVISING_PROMPT_TEMPLATE.format(
            insights=total_insights,
            claim=claim,
            reasoning=reasoning,
            program=program
        ).strip()
        revised_res = self.refiner_llm.call_llm(user_prompt=revised_prompt)
        revised_reasoning = extract_block_by_tags(revised_res, '<reasoning>', '</reasoning>').strip()
        revised_program = extract_block_by_tags(revised_res, '<program>', '</program>').strip()
        revised_item = {
            "claim": claim,
            "reasoning_process": revised_reasoning,
            "program_code": revised_program
        }
        return revised_item