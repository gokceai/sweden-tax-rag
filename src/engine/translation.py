"""Translate indexed Swedish provisions locally, with a bounded text cache."""

from collections import Counter, OrderedDict
from decimal import Decimal
import re
from threading import Lock

from src.core.model_runtime import model_runtime_lock


MAX_INPUT_TOKENS = 240
MAX_OUTPUT_TOKENS = 384
CACHE_SIZE = 512
PASSAGE_BREAK = re.compile(r"\n+|(?<=[.!?])\s+(?=[A-ZÅÄÖ])")
RETRY_BREAK = re.compile(r"\n+|(?<=[.!?])\s+(?=[A-ZÅÄÖ])|\s+(?=[–-]\s+)")
NUMBERED_LIST = re.compile(r"(?m)^\s*\d+\.\s+\S")
SWEDISH_NUMBER = re.compile(r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:,\d+)?")
ENGLISH_NUMBER = re.compile(r"(?:\d{1,3}(?:[, \u00a0\u202f]\d{3})+|\d+)(?:\.\d+)?")
TURKISH_NUMBER = re.compile(r"(?:\d{1,3}(?:[. \u00a0\u202f]\d{3})+|\d+)(?:,\d+)?")


def _numbers(text: str, *, swedish: bool) -> Counter[Decimal]:
    pattern = SWEDISH_NUMBER if swedish else ENGLISH_NUMBER
    commas = "." if swedish else ""
    separators = str.maketrans({" ": "", "\u00a0": "", "\u202f": "", ",": commas})
    return Counter(Decimal(number.translate(separators)) for number in pattern.findall(text))


def _turkish_numbers(text: str) -> Counter[Decimal]:
    separators = str.maketrans({" ": "", "\u00a0": "", "\u202f": "", ",": ".", ".": ""})
    return Counter(Decimal(number.translate(separators)) for number in TURKISH_NUMBER.findall(text))


class SwedishTranslator:
    def __init__(self, model_name: str, revision: str, *, source: str = "sv", target: str = "en"):
        with model_runtime_lock:
            import torch
            from transformers import AutoModelForSeq2SeqLM, MarianTokenizer

            self.torch = torch
            self.tokenizer = MarianTokenizer.from_pretrained(model_name, revision=revision)
            self.model = AutoModelForSeq2SeqLM.from_pretrained(model_name, revision=revision, use_safetensors=True).eval()
        self.source = source
        self.target = target
        self.cache: OrderedDict[str, str | None] = OrderedDict()
        self._cache_lock = Lock()

    def _token_count(self, text: str) -> int:
        return len(self.tokenizer.encode(text, add_special_tokens=False, verbose=False))

    def _split_long_unit(self, text: str) -> list[str]:
        if self._token_count(text) <= MAX_INPUT_TOKENS:
            return [text]
        words = text.split()
        if len(words) < 2:
            return []
        middle = len(words) // 2
        left = self._split_long_unit(" ".join(words[:middle]))
        right = self._split_long_unit(" ".join(words[middle:]))
        return left + right if left and right else []

    def _passages(self, text: str) -> list[str]:
        if NUMBERED_LIST.search(text):
            # Preserve the item boundaries that the model can otherwise merge.
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            pieces = [self._split_long_unit(line) for line in lines]
            return [piece for line in pieces for piece in line] if all(pieces) else []
        if self._token_count(text) <= MAX_INPUT_TOKENS:
            return [text]
        passages = []
        pending = ""
        for unit in filter(None, PASSAGE_BREAK.split(text)):
            parts = self._split_long_unit(unit)
            if not parts:
                return []
            for part in parts:
                joined = f"{pending} {part}".strip()
                if self._token_count(joined) > MAX_INPUT_TOKENS:
                    passages.append(pending)
                    pending = part
                else:
                    pending = joined
        if pending:
            passages.append(pending)
        return passages

    def _translate_passages(self, passages: list[str]) -> list[str | None]:
        translated: list[str | None] = []
        for offset in range(0, len(passages), 4):
            batch = passages[offset:offset + 4]
            inputs = self.tokenizer(batch, return_tensors="pt", padding=True)
            with self.torch.inference_mode():
                outputs = self.model.generate(**inputs, max_length=MAX_OUTPUT_TOKENS + 1, num_beams=2)
            for source, output in zip(batch, outputs, strict=True):
                rendered = self.tokenizer.decode(output, skip_special_tokens=True).strip()
                source_numbers = _numbers(source, swedish=self.source == "sv")
                target_numbers = _turkish_numbers(rendered) if self.target == "tr" else _numbers(rendered, swedish=False)
                valid = (
                    rendered and int(output.ne(self.tokenizer.pad_token_id).sum()) < MAX_OUTPUT_TOKENS
                    and source_numbers == target_numbers
                )
                translated.append(rendered if valid else None)
        return translated

    def _retry_passage(self, source: str) -> str | None:
        passages = [part.strip() for part in RETRY_BREAK.split(source) if part.strip()]
        if len(passages) < 2:
            return None
        translated = self._translate_passages(passages)
        if any(part is None for part in translated):
            return None
        return "\n\n".join(part for part in translated if part is not None)

    def _translate(self, text: str) -> str | None:
        passages = self._passages(text)
        if not passages:
            return None
        translated = []
        for source, english in zip(passages, self._translate_passages(passages), strict=True):
            if english is None:
                english = self._retry_passage(source)
            if english is None:
                return None
            translated.append(english)
        return "\n\n".join(translated)

    def translate(self, text: str) -> str | None:
        with self._cache_lock:
            if text in self.cache:
                self.cache.move_to_end(text)
                return self.cache[text]
        with model_runtime_lock:
            with self._cache_lock:
                if text in self.cache:
                    self.cache.move_to_end(text)
                    return self.cache[text]
            result = self._translate(text)
            with self._cache_lock:
                self.cache[text] = result
                if len(self.cache) > CACHE_SIZE:
                    self.cache.popitem(last=False)
            return result
