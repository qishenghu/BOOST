import inspect
import json
import os
import random
import re
import time
from textwrap import dedent

import autogen
import requests
from prompts import (default_system_prompt, default_system_prompt_random_icl,
                     default_system_prompt_with_insights,
                     default_system_prompt_with_insights_and_fewshot)
from safe_builtin_func import is_safe_numeric, safe_float, safe_int
from tqdm import tqdm
from utils import LLMCallable, retry, track_trajectory

OPENAI_API_BASE = os.getenv('OPENAI_API_BASE', 'https://api.openai.com/v1')

OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')



class BoostChecker(LLMCallable):
    def __init__(self, 
                 model_name='gpt-4.1-mini',
                 api_key=None,
                 api_base=None,
                 verbose=False,
                 seed=42,
                 disable_cache=False,
                 search_url='http://10.96.176.210:8000',
                 num_retrieved=50,
                 temperature=0,
                 system_prompt=default_system_prompt,
                 system_prompt_with_insights=default_system_prompt_with_insights,
                 system_prompt_with_insights_and_fewshot=default_system_prompt_with_insights_and_fewshot,
                 reasoning_guidelines="",
                 program_guidelines="",
                 prompt_backbone_fewshots=None):
        config_list=[
            {
                "model": model_name,
                "api_key": api_key if api_key is not None else OPENAI_API_KEY,
                "api_type": "openai",
                "base_url": api_base if api_base is not None else OPENAI_API_BASE,
            }
        ]
        super().__init__(config_list=config_list, verbose=verbose, seed=seed, disable_cache=disable_cache, temperature=temperature)
        self.system_prompt = system_prompt
        self.system_prompt_random_icl = default_system_prompt_random_icl
        self.system_prompt_with_insights = system_prompt_with_insights
        self.system_prompt_with_insights_and_fewshot = system_prompt_with_insights_and_fewshot
        self.reasoning_guidelines = reasoning_guidelines
        self.program_guidelines = program_guidelines
        self.prompt_backbone_fewshots = prompt_backbone_fewshots
        self.search_url = search_url
        self.num_retrieved = num_retrieved
        self.max_retries = 5
        self.trajectory = []
        self.fewshot_examples_str = ""
        assert system_prompt is not None, "system_prompt is required"
        print(f"Initialized BoostChecker with \nmodel: {model_name}, \nsearch_url: {search_url}, \nnum_retrieved: {num_retrieved}")
    
    @retry(max=5, sleep=1)
    def flashrag_search(self, query: str):
        if query == '':
            return 'invalid query'

        url = f'{self.search_url}/search'
        data = {'query': query, 'top_n': self.num_retrieved}
        response = requests.post(url, json=data)
        retrieval_text = ''
        for i, line in enumerate(response.json()):
            content = line['contents']
            title, content = content.split('\n')[0], " ".join(content.split('\n')[1:])
            retrieval_text += f"# {title}\n{content}\n\n"
        retrieval_text = retrieval_text.strip()
        return retrieval_text


    def retrieve(self, query):
        """
        Given a query, retrieve the evidence from the corpus and return the evidence as a string.
        """
        retrieved_evidence = self.flashrag_search(query)
        return retrieved_evidence
    

    def verify(self, claim, evidence):
        verify_prompt = dedent(f"""
You are a neutral and objective fact-checker. You are given a claim and some evidence information that may support or contradict this claim. Reasoning step by step to arrive at the best possible conclusion. Then, classify the claim as follows:
- True: The claim is supported.
- False: The claim is refuted.

Your output must follow the format:
---
Reasoning: <a step-by-step reasoning process that leads to the final verification result>
Verification Result: <exactly one of [`True`, `False`]>
---

Information: {evidence}

Claim: {claim}

Reasoning:

Verification Result:
""")
        response = self.call_llm(verify_prompt, max_tokens=2048)
        # print(response)
        response = response.strip()
        short_response = response
        if 'Verification Result:' in response:
            short_response = response.split('Verification Result:')[-1]
        
        if any([word in short_response.lower().split() for word in ['false', 'no', 'refuted', 'refutes', 'unsupported', 'contradicts', 'contradict']]):
            return False, response
        elif any([word in short_response.lower().split() for word in ['true', 'yes', 'supported', 'supports', 'support', 'confirmed', 'confirm']]):
            return True, response
        else:
            print(f"Alert!!! wrong answer mapping: {response}")
            return random.sample([True, False], 1)[0], response
    
    
    def question(self, question, evidence="", format="sentence"):
        """
        Given a question, evidence, and desired output format, answer the question.
        Args:
            query (str): The question to answer.
            evidence (str): Optional evidence to base the answer on.
            format (str): Desired output format ("sentence", "entity", "boolean", "temporal", "numeric"). Defaults to "sentence".
        Returns:
            str: Answer in the specified format.
        """
        valid_formats = {"sentence", "entity", "temporal", "numeric",}
        if format not in valid_formats:
            format = "sentence"  # Default to sentence

        # Format-specific instructions
        format_instructions = {
            "sentence": "Answer in complete, standalone, self-contained sentence(s) that fully address the question.",
            "entity": "Answer with a single term, entity, or short phrase that directly answers the question, without additional context.",
            "temporal": "Answer with a standardized time expression: 'YYYY-MM-DD' for exact dates, 'YYYY' for years, 'YYYY-YYYY' for ranges, or 'unknown' if unclear, based on the evidence.",
            "numeric": "Answer with a single integer or floating-point number that directly answers the question, without additional context. The answer should be able to be casted into an integer or float with int() or float() function."
        }

        if evidence == "":
            question_prompt = dedent(
                f"""
                Given the input field `Question`, produce the field `Answer` answering the question.
                ---
                Question: A question that needs to be answered.
                Format: {format_instructions[format]}

                Answer: Return the answer strictly in the specified format.
                ---
                Question: {question}

                Answer:
                """
            )
        else:
            question_prompt = dedent(
                f"""
                Given the input fields `Question` and `Evidence`, produce the field `Answer` answering the question.
                ---
                Question: A question that needs to be answered.
                Evidence: The retrieved evidence that potentially supports or refutes the question.
                Format: {format_instructions[format]}

                Answer: Return the answer strictly in the specified format, based on the evidence.
                ---
                Question: {question}
                Evidence: {evidence}

                Answer:
                """
            )

        response = None
        try:
            retry_count = 0
            max_retries = 4
            add_instruction = ""
            while response is None and retry_count < max_retries:
                try:
                    temperature = 0.
                    if retry_count > 0:
                        temperature = 0.2
                        if format in ["numeric"]:
                            add_instruction = f"\nPlease return the answer in the format of `{format}`, and the answer should be able to be casted into an integer or float with int() or float() function."
                        response = self.call_llm_no_cache(question_prompt + add_instruction, max_tokens=512, temperature=temperature)
                    else:
                        response = self.call_llm(question_prompt, max_tokens=512, temperature=temperature)
                    # Post-process to enforce format
                    response = response.replace('Answer:', '').strip()
                    if format in ["numeric"]:
                        response = response.replace(',', '').strip()
                        assert is_safe_numeric(response), f"The response {response} is not a safe numeric value."
                except Exception as e:
                    print(f"Error: {e}")
                    print(f"Question Prompt: {question_prompt}")
                    time.sleep(1)
                retry_count += 1
            if response is None:
                print(f"Failed to get a response after {max_retries} retries.")
                response = "unknown"  # Fallback for temporal
        except Exception as e:
            print(f"Error: {e}")
            print(f"Question Prompt: {question_prompt}")
            response = "unknown"

        return response
    



    def question_wo_format(self, question, evidence=""):
        """
        Given a question and evidence, answer the question.
        """
        # if evidence == "":
        question_prompt = dedent(
            f"""
            Given the input field `Question`, produce the field `Answer` answering the question.
            ---
            Question: A question that needs to be answered.

            Answer: Complete, standalone, self-contained sentence(s) that address the question. The answer should be self-contained that can be understood independently of the question.
            ---
            Question: {question}

            Answer:
            """
        )
        if evidence != "":
            question_prompt = dedent(
            f"""
            Given the input fields `Question` and `Evidence`, produce the field `Answer` answering the question.
            ---
            Question: A question that needs to be answered.
            Evidence: The retrieved evidence that potentially supports or refutes the question.

            Answer: Complete, standalone, self-contained sentence(s) that address the question based on the evidence. The answer should be self-contained that can be understood independently of the question.
            ---
            Question: {question}
            Evidence: {evidence}

            Answer:
            """
        )
        response = None
        try:
            retry_count = 0
            max_retries = 3
            while response is None and retry_count < max_retries:
                try:
                    response = self.call_llm(question_prompt, max_tokens=512)
                except Exception as e:
                    print(f"Error: {e}")
                    print(f"Question Prompt: {question_prompt}")
                    time.sleep(1)  # 等待1秒后重试
                retry_count += 1
            if response is None:
                print("Failed to get a response after 3 retries.")
        except Exception as e:
            print(f"Error: {e}")
            print(f"Question Prompt: {question_prompt}")
            response = ""

        return response
        
    def parse_reasoning_program(self, reasoning_program):
        try:
            match = re.search(r"```python(.*?)```", reasoning_program.data, re.DOTALL)
            if match:
                program_code = match.group(1).strip()
            else:
                program_code = ""
        except:
            match = re.search(r"```python(.*?)```", reasoning_program, re.DOTALL)
            if match:
                program_code = match.group(1).strip()
            else:
                program_code = ""
        return program_code

    def parse_reasoning_process(self, reasoning_program):
        start_idx = reasoning_program.find('<think>')
        end_idx = reasoning_program.find('</think>')
        if start_idx == -1 or end_idx == -1:
            return ""
        reasoning_code = reasoning_program[start_idx:end_idx+len('</think>')]
        reasoning_code = reasoning_code.replace('<think>', '').replace('</think>', '')
        reasoning_code = reasoning_code.strip()
        return reasoning_code
    

    def execute_reasoning_program(self, program_code):
        import ast
        self.trajectory = []

        @track_trajectory(self.trajectory)
        def retrieve(query):
            return self.retrieve(query)

        @track_trajectory(self.trajectory)
        def verify(claim, evidence):
            return self.verify(claim, evidence)
        
        @track_trajectory(self.trajectory)
        def question(question, evidence, format="sentence"):
            return self.question(question, evidence, format=format)
        
        exec_env = {
            'retrieve': retrieve,
            'verify': verify,
            'question': question,
            'trajectory': self.trajectory,
            'int': safe_int,
            'float': safe_float,
        }

        tree = ast.parse(program_code)
        exec(compile(tree, filename="<ast>", mode="exec"), exec_env)
        if 'final_verification' in program_code:
            final_prediction = exec_env.get('final_verification', None)
        elif 'final_prediction' in program_code:
            final_prediction = exec_env.get('final_prediction', None)
        elif 'verified' in program_code:
            final_prediction = exec_env.get('verified', None)
        else:
            raise ValueError("`final_prediction` or `final_verification` variable is not found or set to None in the reasoning program.")
        self.trajectory = exec_env.get('trajectory', [])
        trajectory = self.trajectory

        if final_prediction is None:
            raise ValueError("`final_prediction` variable is not found or set to None in the reasoning program.")
        
        if isinstance(final_prediction, str):
            if any([word in final_prediction.lower() for word in ['true', 'yes', 'supported']]):
                final_prediction = True
            elif any([word in final_prediction.lower() for word in ['false', 'no', 'refuted']]):
                final_prediction = False
            else:
                raise ValueError(f"`final_prediction` variable is not found or set to None in the reasoning program.")
        
        return final_prediction, trajectory
    

    def forward(self, claim):
        user_prompt = f"Claim: {claim}"
        if self.reasoning_guidelines != "":
            if self.fewshot_examples_str == "": # No fewshot examples
                guidelines = f"Reasoning Guidelines: \n{self.reasoning_guidelines}\n\nProgram Guidelines: \n{self.program_guidelines}"
                system_prompt = self.system_prompt_with_insights.format(
                    guidelines=guidelines
                )
            else:
                guidelines = f"Reasoning Guidelines: \n{self.reasoning_guidelines}\n\nProgram Guidelines: \n{self.program_guidelines}"
                system_prompt = self.system_prompt_with_insights_and_fewshot.format(
                    guidelines=guidelines,
                    examples=self.fewshot_examples_str
                )
        else:
            if self.fewshot_examples_str == "":
                system_prompt = self.system_prompt
            else:
                system_prompt = self.system_prompt_random_icl.format(
                    examples=self.fewshot_examples_str
                )
        self.trajectory = []
        reasoning_process = None
        program_code = None
        final_prediction = None
        trajectory = []
        retry_count = 0
        while final_prediction is None and retry_count < self.max_retries:
            try:
                if retry_count > 0:
                    response = self.call_llm_no_cache(
                        user_prompt=user_prompt,
                        system_prompt=system_prompt,
                        temperature=0.2, # if retry, slightly increase the temperature
                    )
                else:
                    response = self.call_llm(
                        user_prompt=user_prompt,
                        system_prompt=system_prompt,
                    )

                reasoning_process = self.parse_reasoning_process(response)
                program_code = self.parse_reasoning_program(response)

                final_prediction, trajectory = self.execute_reasoning_program(program_code)
            except Exception as e:
                print(f"Error: {e}")
                retry_count += 1
                time.sleep(1)


        return {
            'claim': claim,
            'reasoning_process': reasoning_process,
            'program_code': program_code,
            'trajectory': trajectory,
            'final_prediction': final_prediction,
        }
    
    def batch_forward(self, claims):
        results = []
        for claim in tqdm(claims, desc="Processing batched claims"):
            results.append(self.forward(claim))
        return results
