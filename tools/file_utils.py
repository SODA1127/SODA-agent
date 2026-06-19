import os
from pathlib import Path
from typing import List

def list_files(directory: str, extensions: List[str] = None) -> List[str]:
    """Helper tool to list files in a directory with optional filtering."""
    matches = []
    for root, _, files in os.walk(directory):
        for file in files:
            if not extensions or any(file.endswith(ext) for ext in extensions):
                matches.append(os.path.join(root, file))
    return matches

def read_file_content(file_path: str) -> str:
    """Read content of a specific file."""
    try:
        with open(file_path, "r") as f:
            return f.read()
    except Exception as e:
        return f"Error reading file: {str(e)}"
