"""Settings for labelling: `LabelSettings` from `.env`, and `LabellingConfig` from `config/router_labelling.yaml`."""

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from tokensaver.router.judging import CHECKS

DEFAULT_CONFIG = Path("config/router_labelling.yaml")


class LabellingConfigError(ValueError):
    """`config/router_labelling.yaml` is missing, unreadable or incomplete."""


class LabelSettings(BaseSettings):
    """Only what labelling reads, so the scripts need no database or Redis setting."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    ollama_base_url: str
    small_model: str = Field(min_length=1)
    large_model: str = Field(min_length=1)
    max_output_tokens: int = Field(default=256, gt=0)
    embedding_model: str = Field(min_length=1)
    live_data_model: Path = Path("models/live_data/classifier.json")
    live_data_vocabulary: Path = Path("models/live_data/english_vocabulary.json")
    live_data_threshold: float | None = Field(default=None, ge=0, le=1)
    live_account_records_file: Path = Path("config/live_account_records.yaml")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AnswerConfig(_Strict):
    temperature: float
    seed: int


class JudgeConfig(_Strict):
    model: str = Field(min_length=1)  # on Hugging Face; `revision` is its commit
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    max_tokens: int = Field(gt=0)
    system_prompt: str
    user_prompt: str
    # How the replies are read: see `tokensaver.router.judging`.
    method: Literal["verdict", "rubric", "probabilities"] = "verdict"
    # `rubric`: put before the answer when the dataset has a reference answer.
    reference_prompt: str | None = None
    # `probabilities`: label 0 only when the averaged preference for large is above this.
    margin: float | None = Field(default=None, ge=0, lt=1)


class LabellingConfig(_Strict):
    pool_seed: int
    order_seed: int
    sheet_seed: int
    trial_sheet_seed: int
    shown_pairs: list[str]
    answer: AnswerConfig
    bitext_system_prompt: str
    # Which of `judges` the labels use; the others are there to be compared on the same answers.
    judge_prompt: str
    judges: dict[str, JudgeConfig]
    # The judges that the trust gate may still choose, in order of preference between equals.
    candidates: list[str] = Field(min_length=1)

    @property
    def judge(self) -> JudgeConfig:
        return self.judges[self.judge_prompt]


def load_config(path: Path = DEFAULT_CONFIG) -> LabellingConfig:
    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        config = LabellingConfig.model_validate(raw)
    except (OSError, yaml.YAMLError) as exc:
        raise LabellingConfigError(f"cannot read {path}: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'file'}: {e['msg']}"
            for e in exc.errors()
        )
        raise LabellingConfigError(f"{path}: {problems}") from exc
    if config.judge_prompt not in config.judges:
        raise LabellingConfigError(
            f"{path}: judge_prompt is {config.judge_prompt!r}, which is not one of "
            f"{', '.join(sorted(config.judges)) or 'the judges listed'}"
        )
    if unknown := [c for c in config.candidates if c not in config.judges]:
        raise LabellingConfigError(
            f"{path}: candidates names {', '.join(unknown)}, which is not in judges"
        )
    for version, judge in config.judges.items():
        where = f"{path}: judges.{version}"
        rubric = judge.method == "rubric"
        names = (
            ("{conversation}", "{reference}", "{answer}")
            if rubric
            else ("{conversation}", "{answer_a}", "{answer_b}")
        )
        for name in names:
            if judge.user_prompt.count(name) != 1:
                raise LabellingConfigError(
                    f"{where}.user_prompt must hold {name} exactly once"
                )
        if rubric != (judge.reference_prompt is not None):
            raise LabellingConfigError(
                f"{where}: reference_prompt goes with method rubric, and only with it"
            )
        if judge.reference_prompt and judge.reference_prompt.count("{reference}") != 1:
            raise LabellingConfigError(
                f"{where}.reference_prompt must hold {{reference}} exactly once"
            )
        if rubric and any(f"{c}: " not in judge.user_prompt for c in CHECKS):
            raise LabellingConfigError(
                f"{where}.user_prompt must name every check: {', '.join(CHECKS)}"
            )
        if (judge.method == "probabilities") != (judge.margin is not None):
            raise LabellingConfigError(
                f"{where}: margin goes with method probabilities, and only with it"
            )
    return config
