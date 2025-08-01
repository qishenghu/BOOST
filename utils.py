import inspect
import json
import os
import random
import re
import time
from functools import wraps
from textwrap import dedent

import autogen
import requests
from tqdm import tqdm

OPENAI_API_BASE = os.getenv('OPENAI_API_BASE', 'https://api.openai.com/v1')

OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')


class LLMCallable:
    def __init__(self, config_list=None, verbose=False, seed=42, top_p=1., temperature=0., disable_cache=False):
        if config_list is None:
            config_list = autogen.config_list_from_json("OAI_CONFIG_LIST")
        self.seed = seed
        self.cache_seed = seed if not disable_cache else None
        self.llm = autogen.OpenAIWrapper(config_list=config_list, seed=self.seed, cache_seed=self.cache_seed)
        self.backup_llm = autogen.OpenAIWrapper(config_list=config_list, seed=self.seed, cache_seed=None)
        self.verbose = verbose
        self.top_p = top_p
        self.temperature = temperature

    def call_llm(self, user_prompt, system_prompt=None, **kwargs):
        # system_prompt = "You are a fact-checking expert.\n"
        if system_prompt is not None:
            messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}]
        else:
            messages = [{"role": "user", "content": user_prompt}]
        
        if 'temperature' not in kwargs:
            kwargs['temperature'] = self.temperature
        if 'top_p' not in kwargs:
            kwargs['top_p'] = self.top_p

        response = self.llm.create(messages=messages, 
                                   seed=self.seed, 
                                   **kwargs)
        response = response.choices[0].message.content

        if self.verbose:
            print("LLM response:\n", response)
        return response
    
    def call_llm_no_cache(self, user_prompt, system_prompt=None, **kwargs):
        # system_prompt = "You are a fact-checking expert.\n"
        if system_prompt is not None:
            messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}]
        else:
            messages = [{"role": "user", "content": user_prompt}]
        
        if 'temperature' not in kwargs:
            kwargs['temperature'] = self.temperature
        if 'top_p' not in kwargs:
            kwargs['top_p'] = self.top_p

        response = self.backup_llm.create(messages=messages, 
                                   **kwargs)
        response = response.choices[0].message.content

        if self.verbose:
            print("LLM response:\n", response)
        return response



def retry(max: int=10, sleep: int=1):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            for i in range(max):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    if i == max - 1:
                        print(f"Retry {func.__name__} failed after {max} times")
                    elif sleep:
                        time.sleep(sleep)
        return wrapper
    return decorator


def track_trajectory(trajectory):
    def decorator(func):
        def wrapper(*args, **kwargs):
            result = func(*args, **kwargs)
            trajectory.append({
                'function': func.__name__,
                'args': args,
                'kwargs': kwargs,
                'result': result
            })

            if 'verify' in func.__name__.lower():
                boolean_result = result[0]
                reasoning_str = result[1]
                return boolean_result
            return result
        return wrapper
    return decorator



