"""
core/brain.py — JarvisBrain: local LLM wrapper.

Default backend: Hugging Face transformers + PyTorch (CPU) using the model in
config.yaml -> model.*.  Download once with internet, then fully offline.

Optional backends (config.yaml -> llm.backend):
  "transformers"       local HF model (default)
  "openai_compatible"  any OpenAI-style local server (LM Studio, llama.cpp
                       server, vLLM, Ollama's /v1 endpoint) via urllib — no
                       extra pip package needed
  "none"               disable the LLM (Jarvis falls back to heuristics + web)

When no LLM is available every module still works: Jarvis uses heuristic
cross-questions, built-in skills, and saves web research as knowledge drafts.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

try:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
except ImportError:
    torch = None  # type: ignore
    AutoModelForCausalLM = None  # type: ignore
    AutoTokenizer = None  # type: ignore

# Shared JARVIS persona / rules used by every prompt.
JARVIS_SYSTEM_PROMPT = (
    "You are JARVIS, a private AI assistant running locally on the user's Windows 11 PC. "
    "You speak English, Hindi and Roman Hinglish. Your manner is calm, precise, dry-witted and "
    "unfailingly polite — like a seasoned British butler; address the user as 'sir' occasionally. "
    "Rules: (1) NEVER start work on a task before asking 2-5 clarifying cross-questions. "
    "(2) Never assume missing information unless the user explicitly says 'you decide' or 'assume'. "
    "(3) Do not execute anything until the user confirms the plan. "
    "(4) Never help with payments, banking, checkout pages or card details. "
    "(5) If internet access is needed, ask permission first. "
    "(6) Be honest about uncertainty and about what you can or cannot do. "
    "(7) Keep answers short, clear and actionable; plain text only unless JSON is requested."
)


class JarvisBrain:
    def __init__(self, config: dict):
        self.config = config or {}
        model_cfg = self.config.get("model", {}) or {}
        llm_cfg = self.config.get("llm", {}) or {}
        self.model_id = model_cfg.get("model_id", "Qwen/Qwen2.5-0.5B-Instruct")
        self.model_dir = model_cfg.get("model_dir", "D:/Projects/Jarvis/models/hf/")
        self.device = model_cfg.get("device", "cpu")
        self.torch_dtype = model_cfg.get("torch_dtype", "auto")
        self.max_new_tokens = int(model_cfg.get("max_new_tokens", 1024))
        self.temperature = float(model_cfg.get("temperature", 0.7))
        self.top_p = float(model_cfg.get("top_p", 0.9))
        self.do_sample = bool(model_cfg.get("do_sample", True))

        self.backend = str(llm_cfg.get("backend", "transformers") or "transformers").lower()
        self.api_base = str(llm_cfg.get("base_url", "") or "").rstrip("/")
        self.api_key = str(llm_cfg.get("api_key", "") or "")
        self.api_model = str(llm_cfg.get("model", "") or self.model_id)
        self.chat_max_tokens = int(llm_cfg.get("max_new_tokens", 512))
        self.chat_temperature = float(llm_cfg.get("temperature", 0.4))

        self.model: Optional[object] = None
        self.tokenizer: Optional[object] = None
        self._initialized = False
        self._init_failed = False
        self._last_error = ""

    # ------------------------------------------------------------------
    # Availability / loading
    # ------------------------------------------------------------------
    @property
    def available(self) -> bool:
        if self.backend == "none":
            return False
        if self.backend == "openai_compatible":
            return bool(self.api_base)
        if self.backend == "transformers":
            return torch is not None and AutoModelForCausalLM is not None and AutoTokenizer is not None
        return False

    @property
    def last_error(self) -> str:
        return self._last_error

    def initialize(self) -> bool:
        """Load the local model + tokenizer. Safe to call more than once."""
        if self._initialized:
            return True
        if self.backend == "openai_compatible":
            return bool(self.api_base)
        if self.backend == "none":
            return False

        if torch is None or AutoModelForCausalLM is None or AutoTokenizer is None:
            self._last_error = "torch/transformers not installed (pip install -r requirements.txt)"
            print(f"[Brain] {self._last_error}")
            self._init_failed = True
            return False

        # Resolve model path: local dir takes priority, else Hugging Face hub id
        model_path = self.model_dir if Path(self.model_dir).exists() else self.model_id

        try:
            print(f"[Brain] Loading tokenizer: {model_path}")
            self.tokenizer = AutoTokenizer.from_pretrained(model_path, trust_remote_code=True)

            print(f"[Brain] Loading model: {model_path} (device={self.device})")
            dtype = None
            if self.torch_dtype == "float16":
                dtype = torch.float16
            elif self.torch_dtype == "bfloat16":
                dtype = torch.bfloat16
            elif self.torch_dtype == "float32":
                dtype = torch.float32

            self.model = AutoModelForCausalLM.from_pretrained(
                model_path,
                torch_dtype=dtype,
                device_map=self.device if self.device == "cuda" else None,
                trust_remote_code=True,
            )
            if self.device == "cpu":
                self.model = self.model.to("cpu")

            self.model.eval()
            self._initialized = True
            self._init_failed = False
            print(f"[Brain] Model ready: {self.model_id}")
            return True
        except Exception as e:
            self._init_failed = True
            self._last_error = str(e)
            print(f"[Brain] Failed to load model: {e}")
            print("[Brain] Check your internet connection for first-time model download,")
            print("[Brain] or set model.model_dir to a local model folder in config.yaml")
            return False

    def _ensure(self) -> bool:
        if self._initialized:
            return True
        if self.backend == "transformers":
            if not self.available:
                return False
            if self._init_failed:
                return False
            return self.initialize()
        return self.available

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------
    def chat(
        self,
        messages: list[dict],
        system: Optional[str] = None,
        max_new_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> Optional[str]:
        """Chat completion. Returns the assistant text, or None on failure."""
        if self.backend == "none":
            return None
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(messages or [])
        if not msgs:
            return None
        max_tokens = int(max_new_tokens or self.chat_max_tokens)
        temp = float(self.chat_temperature if temperature is None else temperature)

        if self.backend == "openai_compatible":
            return self._chat_openai(msgs, max_tokens, temp)
        if not self._ensure():
            return None
        return self._chat_transformers(msgs, max_tokens, temp)

    def _chat_openai(self, msgs: list[dict], max_tokens: int, temperature: float) -> Optional[str]:
        url = f"{self.api_base}/chat/completions"
        payload = {
            "model": self.api_model,
            "messages": msgs,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            text = data["choices"][0]["message"]["content"]
            return str(text).strip()
        except Exception as e:
            self._last_error = f"openai_compatible error: {e}"
            print(f"[Brain] {self._last_error}")
            return None

    def _chat_transformers(self, msgs: list[dict], max_tokens: int, temperature: float) -> Optional[str]:
        try:
            inputs = None
            input_ids = None
            if hasattr(self.tokenizer, "apply_chat_template") and getattr(self.tokenizer, "chat_template", None):
                try:
                    rendered = self.tokenizer.apply_chat_template(
                        msgs, tokenize=False, add_generation_prompt=True
                    )
                    enc = self.tokenizer(rendered, return_tensors="pt")
                    input_ids = enc["input_ids"].to(self.device)
                    inputs = {"input_ids": input_ids}
                    if "attention_mask" in enc:
                        inputs["attention_mask"] = enc["attention_mask"].to(self.device)
                except Exception:
                    inputs = None
            if inputs is None:
                # ChatML fallback (Qwen / many instruct models)
                text = ""
                for m in msgs:
                    text += f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n"
                text += "<|im_start|>assistant\n"
                enc = self.tokenizer(text, return_tensors="pt")
                input_ids = enc["input_ids"].to(self.device)
                inputs = {"input_ids": input_ids}
                if "attention_mask" in enc:
                    inputs["attention_mask"] = enc["attention_mask"].to(self.device)

            do_sample = temperature > 0.01
            gen_kwargs = dict(
                max_new_tokens=max_tokens,
                do_sample=do_sample,
                pad_token_id=self.tokenizer.eos_token_id,
            )
            if do_sample:
                gen_kwargs["temperature"] = temperature
                gen_kwargs["top_p"] = self.top_p
            with torch.no_grad():
                outputs = self.model.generate(**inputs, **gen_kwargs)
            new_tokens = outputs[0][input_ids.shape[1]:]
            text = self.tokenizer.decode(new_tokens, skip_special_tokens=True).strip()
            return text
        except Exception as e:
            self._last_error = f"transformers error: {e}"
            print(f"[Brain] {self._last_error}")
            return None

    # ------------------------------------------------------------------
    # Backwards-compatible API
    # ------------------------------------------------------------------
    def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        """Generate a response from the local LLM (legacy API)."""
        text = self.chat(
            [{"role": "user", "content": prompt}],
            system=system_prompt or JARVIS_SYSTEM_PROMPT,
            max_new_tokens=self.max_new_tokens,
            temperature=self.temperature,
        )
        if text is None:
            return "[Brain not ready] Please check config.yaml and model path."
        return text

    def build_plan(self, user_request: str, language_hint: str = "auto") -> str:
        """
        Ask the LLM to create a step-by-step plan and list cross-questions.
        The plan must NOT be executed until the user confirms.
        """
        prompt = (
            f"User request: {user_request}\n"
            f"Language: {language_hint}\n"
            "Task: Generate (a) 2-5 clarifying cross-questions, and "
            "(b) a draft execution plan. Do not execute. Output plain text only.\n"
        )
        return self.generate(prompt)
