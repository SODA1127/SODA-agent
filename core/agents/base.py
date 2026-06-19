import requests
from typing import Dict, Optional

class BaseAgent:
    def __init__(self, name: str, role: str, model: str):
        self.name = name
        self.role = role
        self.model = model
        self.api_base = "http://localhost:1234/v1"

    def execute(self, prompt: str, system_prompt: str, context: Optional[Dict] = None) -> str:
        print(f"[{self.name}] Connecting to LM Studio ({self.model})...")
        try:
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": f"{system_prompt}\nYour specific role: {self.role}"},
                    {"role": "user", "content": prompt}
                ],
                "temperature": 0.3
            }
            response = requests.post(f"{self.api_base}/chat/completions", json=payload, timeout=180)
            response.raise_for_status()
            return response.json()["choices"][0]["message"]["content"]
        except Exception as e:
            return f"Error in {self.name}: {str(e)}"
