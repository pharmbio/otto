from __future__ import annotations
from langchain.tools import tool
from backend.local_python_executor import local_python_executor, reset_executor_state, BASE_BUILTIN_MODULES, InterpreterError
from core.platform import egress
from core.tools.workspace import scope_variables


DEFAULT_AUTHORIZED_IMPORTS = [
    # The agent's own packages: skill helpers are imported by full package path
    # (`from skills.<skill>.scripts.<module> import ...`), and `cage2_automation` carries the
    # lab's process base class and platform config.
    'app',
    'backend',
    'cage2_automation',
    'core',
    'skills',
    'web',
    'json',
    'pathlib',
    'sqlalchemy',
    'dotenv',
    'os',
    'sys',
    'pandas',
    'rdkit',
    'numpy',
    'matplotlib',
    'rdkit',
    'seaborn',
    'scipy',
    'sklearn',
    'skimage',
    'PIL',
    'imageio',
    'tifffile',
    'fuzzywuzzy',
    'Bio',
    'posixpath',
    'ntpath',
    'pybel',
    'requests',
    'openpyxl',
    'httpx',
    'pubchempy',
    'chembl_webresource_client',
    # stdlib, used by the data_visualization skill (theme block, panel labels)
    'warnings',
    'string',
    # Standard library, by category rather than by incident: the agent writes
    # files, tables, text and numbers, and three separate runs each lost a call
    # to a different missing name here (`csv`, then `log` as a variable, then
    # `glob`). None of these starts a process, opens a socket or loads code,
    # and `os`, `pathlib`, `requests` and `httpx` are already authorised, so
    # they widen nothing. What keeps the sandbox closed is the list that is
    # *not* here -- subprocess, socket, urllib, ctypes, importlib, pickle,
    # inspect, builtins -- together with the dunder guard and the AST
    # interpreter. Judge a new name by that rule, not by who asked for it.
    #   paths and files
    'glob',
    'fnmatch',
    'tempfile',
    'io',
    #   text
    'textwrap',
    'difflib',
    'pprint',
    'shlex',
    #   tables, bytes, digests
    'csv',
    'base64',
    'hashlib',
    'uuid',
    'struct',
    'array',
    'gzip',
    'zipfile',
    #   numbers
    'decimal',
    'fractions',
    'numbers',
    'cmath',
    #   structures and plumbing
    'copy',
    'functools',
    'operator',
    'heapq',
    'bisect',
    'dataclasses',
    'enum',
    'typing',
    'abc',
    'contextlib',
    #   time
    'calendar',
    'zoneinfo',
]
authorized_imports = sorted(set(BASE_BUILTIN_MODULES) | set(DEFAULT_AUTHORIZED_IMPORTS))



@tool
def python_executor(code: str):
    """Execute Python code safely with restricted imports.
    
    Variables defined in previous executions are preserved and available in subsequent
    executions, providing persistent state across code blocks within the session.
    The active conversation's output scope is also injected on every call via
    `conversation_id`, `output_root`, `output_root_path`, `output_scope`,
    `ensure_output_dir(...)`, and `prepare_output_path(...)`.
    
    Args:
        code (str): The code to execute.
        
    Returns:
        The result of the execution.
    """
    try:
        # `requests`, `httpx` and the agent's own packages are authorised, so the lab
        # platform has to be put out of reach here: a run starts only after the
        # human approved the files (core/platform/egress.py).
        with egress.sandbox():
            return local_python_executor(
                code,
                authorized_imports,
                variables=scope_variables(),
            )
    except InterpreterError as exc:
        return {
            "ok": False,
            "error_type": "InterpreterError",
            "error": str(exc),
            "input_code": code,
            "authorized_imports": authorized_imports,
        }


@tool
def reset_python_state():
    """Reset the Python execution state.
    
    This clears all variables and functions defined in previous executions,
    providing a clean slate for new code execution. Use this when you need
    to start fresh or clear accumulated state.
    
    Returns:
        str: Confirmation message.
    """
    reset_executor_state()
    return "Python execution state has been reset. All previous variables and functions have been cleared."
