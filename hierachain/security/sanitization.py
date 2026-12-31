"""
Input/Output Sanitization Utilities for HieraChain API

This module provides security functions to sanitize user input before storage
and sanitize output before returning to clients to prevent:
- Stored XSS (Cross-Site Scripting)
- Template Injection (SSTI)
- Log Injection
- JSON Injection / Prototype Pollution
"""

import html
import logging
import re
from collections.abc import Mapping, Sequence
from typing import TypeVar, overload

logger = logging.getLogger(__name__)
_Key = TypeVar("_Key")
_Value = TypeVar("_Value")


# Dangerous patterns that should be neutralized
TEMPLATE_PATTERNS = [
    r"\{\{.*?\}\}",      # Jinja2/Django/Angular: {{...}}
    r"\$\{.*?\}",        # JavaScript/Java Template: ${...}
    r"#\{.*?\}",         # Ruby ERB: #{...}
    r"<%.*?%>",          # JSP/ASP/ERB: <%...%>
    r"\{\%.*?\%\}",      # Jinja2 blocks: {%...%}
]

LOG_INJECTION_CHARS = ["\n", "\r", "\x1b", "\x00"]


def _sanitize_html_context(value: str) -> str:
    """Sanitize for HTML/general context - prevents XSS and template injection."""
    result = html.escape(value)

    # Neutralize template expressions with single regex pass
    combined_pattern = "|".join(TEMPLATE_PATTERNS)
    return re.sub(combined_pattern, "[TEMPLATE_BLOCKED]", result)


def _sanitize_log_context(value: str) -> str:
    """Sanitize for log context - prevents log injection."""
    return value.translate({ord(c): ord(" ") for c in LOG_INJECTION_CHARS})


def _sanitize_filename_context(value: str) -> str:
    """Sanitize for filename context - prevents path traversal."""
    v = value.replace("\\", "/")
    parts = v.split("/")
    safe = []
    for p in parts:
        if p in ("", ".", ".."):
            continue
        if re.match(r"^[a-zA-Z0-9_\-~.]+$", p):
            safe.append(p)
    return "_".join(safe) if safe else "_"


# Context-specific sanitizers mapping
_CONTEXT_SANITIZERS = {
    "general": _sanitize_html_context,
    "html": _sanitize_html_context,
    "log": _sanitize_log_context,
    "filename": _sanitize_filename_context,
}


def sanitize_string(value: str, context: str = "general") -> str:
    """
    Sanitize a string value based on context.
    
    Args:
        value: String to sanitize
        context: Sanitization context ('general', 'html', 'log', 'filename')
        
    Returns:
        Sanitized string
    """
    if not isinstance(value, str):
        return value
    
    sanitizer = _CONTEXT_SANITIZERS.get(context)
    return sanitizer(value) if sanitizer else value


def _sanitize_value(value: object, context: str) -> object:
    """Sanitize a single value based on its type using pattern matching."""
    match value:
        case str():
            return sanitize_string(value, context)
        case dict():
            return sanitize_dict(value, context)
        case list():
            return sanitize_list(value, context)
        case _:
            return value


def sanitize_dict(data: Mapping[_Key, object], context: str = "general") -> dict[_Key | str, object]:
    """
    Recursively sanitize all string values in a dictionary.
    
    Args:
        data: Dictionary to sanitize
        context: Sanitization context
        
    Returns:
        Sanitized dictionary
    """
    return {
        sanitize_string(str(key), context)
        if isinstance(key, str) else key: _sanitize_value(value, context)
        for key, value in data.items()
    }


def sanitize_list(data: Sequence[object], context: str = "general") -> list[object]:
    """
    Recursively sanitize all string values in a list.
    
    Args:
        data: List to sanitize
        context: Sanitization context
        
    Returns:
        Sanitized list
    """
    return [_sanitize_value(item, context) for item in data]


@overload
def sanitize_for_output(data: str, context: str = "general") -> str:
    ...


@overload
def sanitize_for_output(data: dict[_Key, _Value], context: str = "general") -> dict[_Key | str, object]:
    ...


@overload
def sanitize_for_output(data: list[_Value], context: str = "general") -> list[object]:
    ...


@overload
def sanitize_for_output(data: object, context: str = "general") -> object:
    ...


def sanitize_for_output(data: object, context: str = "general") -> object:
    """
    Sanitize data before returning in API response.
    
    Args:
        data: Data to sanitize (string, dict, list, or other)
        context: Sanitization context
        
    Returns:
        Sanitized data
    """
    match data:
        case str():
            return sanitize_string(data, context)
        case dict():
            return sanitize_dict(data, context)
        case list():
            return sanitize_list(data, context)
        case _:
            return data


def sanitize_error_message(error: Exception) -> str:
    """
    Sanitize error message before returning to client.
    Removes sensitive information like file paths, stack traces, etc.
    
    Args:
        error: Exception object
        
    Returns:
        Safe error message
    """
    error_str: str = str(error)
    
    # Remove file paths
    error_str = re.sub(r'[A-Za-z]:\\\S+', '[PATH]', error_str)
    error_str = re.sub(r'/\S+\.(?:py|so|dll|dylib|json|yaml|yml|ini|db|log|txt|xml|toml)', '[PATH]/[FILE]', error_str)
    error_str = re.sub(r'/(?:home|var|app|opt|tmp|usr|etc|lib|bin|sbin)/\S+', '[PATH]', error_str)
    
    # Remove line numbers from tracebacks
    error_str = re.sub(r'line \d+', 'line [N]', error_str)
    
    # Truncate long messages
    if len(error_str) > 200:
        error_str = error_str[:200] + "..."
    
    return error_str


def is_safe_input(value: str, max_length: int = 10000) -> tuple[bool, str]:
    """
    Check if input is safe to store.
    
    Args:
        value: Input string to check
        max_length: Maximum allowed length
        
    Returns:
        Tuple of (is_safe, reason)
    """
    if not isinstance(value, str):
        return True, "Not a string"
    
    if len(value) > max_length:
        return False, f"Input exceeds maximum length of {max_length}"
    
    # Check for obvious attack patterns
    dangerous_patterns = [
        (r"<script", "Script tag detected"),
        (r"javascript:", "JavaScript URI detected"),
        (r"\{\{.*\}\}", "Template expression detected"),
        (r"\$\{.*\}", "Template expression detected"),
        (r"<%.*%>", "Template expression detected"),
    ]
    
    for pattern, reason in dangerous_patterns:
        if re.search(pattern, value, re.IGNORECASE):
            logger.warning("Potentially dangerous input rejected: %s", reason)
            # Reject dangerous input instead of just logging
            return False, f"Input rejected: {reason}"
    
    return True, "Input accepted"
