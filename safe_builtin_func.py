import re

# Save the original built-in functions
_original_int = int
_original_float = float


def safe_float(x):
    """
    Robust version of float() that handles strings with extra formatting.
    - Strips leading/trailing whitespace.
    - Removes commas (thousands separators).
    - Removes optional leading currency symbols like '$' or '€'.
    - Handles scientific notation.
    - Attempts conversion; raises ValueError if invalid.
    """
    if isinstance(x, str):
        x = x.strip()
        x = x.replace('$', '').replace('€', '').replace('£', '').replace('¥', '')
        x = x.replace(',', '')

        if '-' in x and (not x.startswith('-')):
            x = x.split('-')[0]

    return _original_float(x)


def safe_int(x, *args, **kwargs):
    """
    Robust version of int() that handles strings with extra formatting.
    - Strips leading/trailing whitespace.
    - Removes commas (thousands separators).
    - Removes optional leading currency symbols like '$' or '€'.
    - Attempts conversion; raises ValueError if invalid.
    """
    x = safe_float(x)
    
    return _original_int(x, *args, **kwargs)


def is_safe_numeric(s):
    is_safe = False
    try:
        tmp = safe_int(s)
        is_safe = True
        return is_safe
    except:
        return is_safe
