"""A tiny numpy MLP on a synthetic two-moons dataset.

The model is incidental -- it exists to be a long, checkpointable job that
behaves like real training.  numpy only, so there is no heavy install on
demo day.
"""

from __future__ import annotations

from typing import Dict, Tuple

import numpy as np


def make_moons(n: int = 600, noise: float = 0.2, seed: int = 0) -> Tuple[np.ndarray, np.ndarray]:
    """Two interleaving half-circles -- not linearly separable, so training matters."""
    rng = np.random.default_rng(seed)
    n_out = n // 2
    n_in = n - n_out
    theta_out = np.pi * rng.random(n_out)
    theta_in = np.pi * rng.random(n_in)
    outer = np.stack([np.cos(theta_out), np.sin(theta_out)], axis=1)
    inner = np.stack([1.0 - np.cos(theta_in), 0.5 - np.sin(theta_in)], axis=1)
    X = np.concatenate([outer, inner], axis=0) + rng.normal(0.0, noise, size=(n, 2))
    y = np.concatenate([np.zeros(n_out), np.ones(n_in)]).reshape(-1, 1)
    idx = rng.permutation(n)
    return X[idx], y[idx]


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -60, 60)))


class MLP:
    """One hidden layer, tanh activation, binary cross-entropy loss."""

    def __init__(self, n_features: int = 2, hidden: int = 16, seed: int = 0) -> None:
        rng = np.random.default_rng(seed)
        self.W1 = rng.normal(0, 0.5, size=(n_features, hidden))
        self.b1 = np.zeros((1, hidden))
        self.W2 = rng.normal(0, 0.5, size=(hidden, 1))
        self.b2 = np.zeros((1, 1))

    # ---------------------------------------------------------------- passes
    def forward(self, X: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        h = np.tanh(X @ self.W1 + self.b1)
        p = _sigmoid(h @ self.W2 + self.b2)
        return h, p

    def loss(self, p: np.ndarray, y: np.ndarray) -> float:
        eps = 1e-9
        return float(-np.mean(y * np.log(p + eps) + (1 - y) * np.log(1 - p + eps)))

    def train_epoch(self, X: np.ndarray, y: np.ndarray, lr: float = 0.1) -> float:
        h, p = self.forward(X)
        n = X.shape[0]
        d_out = (p - y) / n
        dW2 = h.T @ d_out
        db2 = d_out.sum(axis=0, keepdims=True)
        d_h = (d_out @ self.W2.T) * (1.0 - h ** 2)
        dW1 = X.T @ d_h
        db1 = d_h.sum(axis=0, keepdims=True)

        self.W2 -= lr * dW2
        self.b2 -= lr * db2
        self.W1 -= lr * dW1
        self.b1 -= lr * db1
        return self.loss(p, y)

    def accuracy(self, X: np.ndarray, y: np.ndarray) -> float:
        _, p = self.forward(X)
        return float(np.mean((p >= 0.5) == (y >= 0.5)))

    # ------------------------------------------------------------ checkpoint
    def state(self) -> Dict[str, np.ndarray]:
        return {"W1": self.W1, "b1": self.b1, "W2": self.W2, "b2": self.b2}

    def load_state(self, state: Dict[str, np.ndarray]) -> None:
        self.W1 = np.array(state["W1"])
        self.b1 = np.array(state["b1"])
        self.W2 = np.array(state["W2"])
        self.b2 = np.array(state["b2"])
