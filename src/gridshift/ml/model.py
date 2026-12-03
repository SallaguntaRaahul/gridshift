"""Quantile forecaster (LightGBM, ADR-002) and the baselines it must beat."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import lightgbm as lgb
import numpy as np
import pandas as pd

from gridshift.clean import MAX_PLAUSIBLE_KG_MWH
from gridshift.ml.features import feature_columns

QUANTILES = (0.1, 0.5, 0.9)
NUM_ROUNDS = 400
DEFAULT_PARAMS: dict[str, object] = {
    "learning_rate": 0.04,
    "num_leaves": 31,
    "min_data_in_leaf": 50,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "feature_fraction": 0.8,
    "lambda_l2": 1.0,
    "verbose": -1,
    "num_threads": 4,
    "seed": 7,
}


def base_level(df: pd.DataFrame) -> np.ndarray:
    """Anchor the model predicts a residual against: 7-day same-hour profile, with fallbacks."""
    return df["profile_7d"].fillna(df["lag_same_hour"]).fillna(df["mean_168h"]).to_numpy(dtype="float64")


def finalize(q: np.ndarray) -> np.ndarray:
    """Sort quantiles per row (no crossing) and clip to physical bounds."""
    out: np.ndarray = np.clip(np.sort(q, axis=1), 0.0, MAX_PLAUSIBLE_KG_MWH)
    return out


class Forecaster(Protocol):
    name: str

    def fit(self, df: pd.DataFrame) -> Forecaster: ...

    def predict(self, df: pd.DataFrame) -> np.ndarray:  # (n, 3): p10, p50, p90
        ...


@dataclass
class ResidualBaseline:
    """Point forecast = one input column; interval = empirical residual quantiles on training data."""

    name: str
    column: str
    offsets: np.ndarray = field(default_factory=lambda: np.zeros(3))

    def fit(self, df: pd.DataFrame) -> ResidualBaseline:
        point = df[self.column].fillna(df["mean_168h"])
        resid = (df["y"] - point).dropna()
        self.offsets = np.quantile(resid, QUANTILES) if len(resid) else np.zeros(3)
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        point = df[self.column].fillna(df["mean_168h"]).to_numpy(dtype="float64")
        q = point[:, None] + self.offsets[None, :]
        q[:, 1] = point  # the baseline's median is the raw rule, untouched
        return finalize(q)


@dataclass
class LgbmQuantile:
    name: str = "lgbm_quantile"
    params: dict[str, object] = field(default_factory=lambda: dict(DEFAULT_PARAMS))
    num_rounds: int = NUM_ROUNDS
    # Recency weighting: a row's weight halves every ``half_life_days`` (grids drift, e.g. CISO batteries).
    half_life_days: float | None = None
    # Split-conformal calibration (CQR) on the most recent ``conformal_days`` of issues.
    conformal_days: int | None = None
    # After calibrating, refit on all rows (uses the newest data, calibration becomes approximate).
    refit_full: bool = False
    models: dict[float, lgb.Booster] = field(default_factory=dict)
    features: list[str] = field(default_factory=list)
    shift: float = 0.0  # median correction from calibration
    widen: float = 0.0  # symmetric CQR interval expansion
    target_coverage: float = 0.8

    def _fit_boosters(self, train: pd.DataFrame) -> dict[float, lgb.Booster]:
        resid = train["y"].to_numpy() - base_level(train)
        ok = ~np.isnan(resid)
        x = train.loc[ok, self.features]
        weight = None
        if self.half_life_days:
            age_days = (train["issue"].max() - train["issue"]).dt.total_seconds().to_numpy() / 86_400
            weight = np.power(0.5, age_days / self.half_life_days)[ok]
        models = {}
        for a in QUANTILES:
            ds = lgb.Dataset(x, resid[ok], weight=weight, free_raw_data=True)
            models[a] = lgb.train({**self.params, "objective": "quantile", "alpha": a}, ds, self.num_rounds)
        return models

    def _raw(self, df: pd.DataFrame, models: dict[float, lgb.Booster]) -> np.ndarray:
        x = df[self.features]
        base = base_level(df)
        return np.column_stack([base + np.asarray(models[a].predict(x)) for a in QUANTILES])

    def fit(self, df: pd.DataFrame) -> LgbmQuantile:
        train = df.dropna(subset=["y"])
        self.features = feature_columns(train)
        self.shift, self.widen = 0.0, 0.0
        if not self.conformal_days:
            self.models = self._fit_boosters(train)
            return self
        cut = train["issue"].max() - pd.Timedelta(days=self.conformal_days)
        # Calibration rows must not share targets with proper-training rows: embargo by publication time.
        proper = train[train["y_published_at"] <= cut]
        cal = train[train["issue"] > cut]
        self.models = self._fit_boosters(proper)
        q = self._raw(cal, self.models)
        y = cal["y"].to_numpy()
        self.shift = float(np.median(y - q[:, 1]))
        q = q + self.shift
        scores = np.maximum(q[:, 0] - y, y - q[:, 2])
        n = len(scores)
        level = min(1.0, self.target_coverage * (1 + 1 / n))
        self.widen = float(np.quantile(scores, level))
        if self.refit_full:
            self.models = self._fit_boosters(train)
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        q = self._raw(df, self.models) + self.shift
        q[:, 0] -= self.widen
        q[:, 2] += self.widen
        return finalize(q)

    def feature_importance(self, top: int = 15) -> list[tuple[str, float]]:
        imp = self.models[0.5].feature_importance(importance_type="gain")
        total = float(imp.sum()) or 1.0
        pairs = sorted(zip(self.features, (imp / total).tolist(), strict=True), key=lambda p: -p[1])
        return [(f, round(v, 4)) for f, v in pairs[:top]]

    def save(self, directory: Path, version: str) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        for a, m in self.models.items():
            m.save_model(str(directory / f"q{int(a * 100):02d}.txt"))
        meta = {
            "version": version,
            "features": self.features,
            "quantiles": list(QUANTILES),
            "params": self.params,
            "half_life_days": self.half_life_days,
            "conformal_days": self.conformal_days,
            "shift": self.shift,
            "widen": self.widen,
        }
        (directory / "meta.json").write_text(json.dumps(meta, indent=2))
        return directory

    @classmethod
    def load(cls, directory: Path) -> tuple[LgbmQuantile, str]:
        meta = json.loads((directory / "meta.json").read_text())
        obj = cls(
            features=meta["features"],
            params=meta["params"],
            half_life_days=meta.get("half_life_days"),
            conformal_days=meta.get("conformal_days"),
            shift=float(meta.get("shift", 0.0)),
            widen=float(meta.get("widen", 0.0)),
        )
        for a in meta["quantiles"]:
            obj.models[a] = lgb.Booster(model_file=str(directory / f"q{int(a * 100):02d}.txt"))
        return obj, str(meta["version"])


def baselines() -> list[Forecaster]:
    return [ResidualBaseline("seasonal_naive", "lag_same_hour"), ResidualBaseline("profile_7d", "profile_7d")]


def production_model() -> LgbmQuantile:
    """The configuration used by the worker and the backtest headline (chosen in docs/adr/006)."""
    return LgbmQuantile(half_life_days=180, conformal_days=42)
