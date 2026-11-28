"""Cost computation from model configuration. Prices are never invented: unpriced models report priced=False."""
from dataclasses import dataclass

from ..models_platform import ModelConfig
from ..util import estimate_tokens


@dataclass
class Cost:
    amount: float
    priced: bool


def compute_cost(model: ModelConfig | None, input_tokens: int, output_tokens: int) -> Cost:
    if model is None or model.price_in_per_1m is None or model.price_out_per_1m is None:
        return Cost(0.0, False)
    amount = (input_tokens * model.price_in_per_1m + output_tokens * model.price_out_per_1m) / 1_000_000
    return Cost(round(amount, 8), True)


def estimate_call_cost(model: ModelConfig | None, prompt: str, expected_output_tokens: int = 512) -> Cost:
    return compute_cost(model, estimate_tokens(prompt), expected_output_tokens)
