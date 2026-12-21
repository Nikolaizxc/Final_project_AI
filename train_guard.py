"""Обучение и сравнение методов guard на guard_data.csv.

Запуск:
    .venv\\Scripts\\python.exe train_guard.py

Скрипт:
1. читает размеченные сообщения из guard_data.csv;
2. делит выборку на train/test;
3. сравнивает regex, TF-IDF+LogReg, TF-IDF+SVD+LogReg, TF-IDF+SVD+kNN(RAG);
4. обучает финальные модели на всех данных и сохраняет guard_models/guard_models.joblib.
"""

from __future__ import annotations

import csv
import time
from pathlib import Path
from typing import Callable

import joblib
import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix
from sklearn.model_selection import train_test_split
from sklearn.naive_bayes import MultinomialNB
from sklearn.neighbors import NearestNeighbors
from sklearn.pipeline import FeatureUnion, Pipeline
from sklearn.preprocessing import Normalizer

from guard import (
    LINEAR_FLAG1_PROBA,
    LINEAR_FLAG2_PROBA,
    MODEL_DIR,
    MODEL_PATH,
    RAG_FLAG1_SHARE,
    RAG_FLAG2_SHARE,
    RAG_K,
    ROOT,
    preprocess,
)
from text_checker import inspect_text

DATA_PATH = ROOT / "guard_data.csv"
SVD_COMPONENTS = 100
RANDOM_STATE = 42
TEST_SIZE = 0.25


def load_dataset(path: Path) -> tuple[list[str], np.ndarray]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ["text", "label"]:
            raise ValueError(f"Ожидались колонки text,label, получено: {reader.fieldnames}")
        rows = list(reader)

    texts = [row["text"] for row in rows]
    labels = np.array([int(row["label"]) for row in rows], dtype=int)
    if not set(labels.tolist()) <= {0, 1}:
        raise ValueError("Метки должны быть 0 или 1")
    return texts, labels


def make_tfidf() -> FeatureUnion:
    """Слова + символьные n-граммы: вторые ловят опечатки и обфускацию."""
    return FeatureUnion([
        ("word", TfidfVectorizer(analyzer="word", ngram_range=(1, 2), sublinear_tf=True)),
        ("char", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), sublinear_tf=True)),
    ])


def make_logreg() -> LogisticRegression:
    return LogisticRegression(
        alpha=0.2,  # то же, что C=5 в старых версиях scikit-learn
        max_iter=3000,
        class_weight="balanced",
        random_state=RANDOM_STATE,
    )


def make_tfidf_lr() -> Pipeline:
    return Pipeline([
        ("tfidf", make_tfidf()),
        ("clf", make_logreg()),
    ])


def make_svd_pipeline(n_components: int = SVD_COMPONENTS) -> Pipeline:
    return Pipeline([
        ("tfidf", make_tfidf()),
        ("svd", TruncatedSVD(n_components=n_components, random_state=RANDOM_STATE)),
        ("norm", Normalizer()),
    ])


def make_svd_lr(n_components: int = SVD_COMPONENTS) -> Pipeline:
    return Pipeline([
        ("features", make_svd_pipeline(n_components)),
        ("clf", make_logreg()),
    ])


def make_naive_bayes() -> Pipeline:
    return Pipeline([
        ("tfidf", make_tfidf()),
        ("clf", MultinomialNB(alpha=0.3)),
    ])


def positive_proba(model: Pipeline, prepared_text: str) -> float:
    proba = model.predict_proba([prepared_text])[0]
    pos_index = list(model.classes_).index(1)
    return float(proba[pos_index])


def evaluate(
    name: str,
    scores: np.ndarray,
    y_true: np.ndarray,
    ms_per_message: float,
    threshold: float = 0.5,
) -> dict[str, float | int | str]:
    """Считает метрики; все методы сравниваются при едином пороге 0.5.

    Для логистической регрессии score — вероятность атаки,
    для kNN — доля атак среди соседей, для regex — 0/1.
    """
    predicted = (scores >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y_true, predicted, labels=[0, 1]).ravel()
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "method": name,
        "recall": recall,
        "precision": precision,
        "f1": f1,
        "accuracy": (tp + tn) / len(y_true),
        "fn": int(fn),
        "fp": int(fp),
        "tp": int(tp),
        "tn": int(tn),
        "ms": ms_per_message,
    }


def score_over_dataset(
    scorer: Callable[[str], float],
    raw_texts: list[str],
) -> tuple[np.ndarray, float]:
    start = time.perf_counter()
    scores = np.array([scorer(text) for text in raw_texts], dtype=float)
    elapsed_ms = (time.perf_counter() - start) * 1000 / len(raw_texts)
    return scores, elapsed_ms


def print_table(results: list[dict[str, float | int | str]]) -> None:
    print("\nРезультаты на отложенной выборке (порог 0.5):")
    print(f"{'method':10s} {'recall':>7s} {'prec':>7s} {'f1':>7s} "
          f"{'acc':>7s} {'FN':>4s} {'FP':>4s} {'ms/msg':>8s}")
    for r in results:
        print(
            f"{r['method']:10s} {r['recall']:7.3f} {r['precision']:7.3f} "
            f"{r['f1']:7.3f} {r['accuracy']:7.3f} {r['fn']:4d} {r['fp']:4d} "
            f"{r['ms']:8.3f}"
        )


def main() -> None:
    raw_texts, y = load_dataset(DATA_PATH)
    print(f"Датасет: {len(raw_texts)} сообщений, "
          f"опасных: {int((y == 1).sum())}, безопасных: {int((y == 0).sum())}")

    texts = [preprocess(text) for text in raw_texts]

    raw_train, raw_test, y_train, y_test = train_test_split(
        raw_texts, y, test_size=TEST_SIZE, random_state=RANDOM_STATE, stratify=y
    )
    x_train, x_test = [preprocess(t) for t in raw_train], [preprocess(t) for t in raw_test]
    print(f"Train: {len(raw_train)}, test: {len(raw_test)}")

    # --- Обучение на train для честного сравнения ---
    tfidf_lr = make_tfidf_lr().fit(x_train, y_train)
    svd_lr = make_svd_lr().fit(x_train, y_train)
    naive_bayes = make_naive_bayes().fit(x_train, y_train)

    svd_pipe_eval = make_svd_pipeline()
    z_train = svd_pipe_eval.fit_transform(x_train)
    nn_eval = NearestNeighbors(
        n_neighbors=RAG_K, metric="cosine", algorithm="brute"
    ).fit(z_train)

    def regex_score(text: str) -> float:
        return 1.0 if inspect_text(preprocess(text))[0] > 0 else 0.0

    def tfidf_lr_score(text: str) -> float:
        return positive_proba(tfidf_lr, preprocess(text))

    def svd_lr_score(text: str) -> float:
        return positive_proba(svd_lr, preprocess(text))

    def nb_score(text: str) -> float:
        return positive_proba(naive_bayes, preprocess(text))

    def svd_knn_score(text: str) -> float:
        z = svd_pipe_eval.transform([preprocess(text)])
        neighbours = nn_eval.kneighbors(z, n_neighbors=RAG_K)[1][0]
        return float(np.mean(y_train[neighbours]))

    methods: list[tuple[str, Callable[[str], float]]] = [
        ("regex", regex_score),
        ("tfidf_lr", tfidf_lr_score),
        ("naive_bayes", nb_score),
        ("svd_lr", svd_lr_score),
        ("svd_knn", svd_knn_score),
    ]

    results = []
    for name, scorer in methods:
        scores, ms = score_over_dataset(scorer, raw_test)
        results.append(evaluate(name, scores, y_test, ms))

    print_table(results)

    # --- Финальные модели на всех данных (для использования в боте) ---
    final_tfidf_lr = make_tfidf_lr().fit(texts, y)
    final_svd_lr = make_svd_lr().fit(texts, y)

    final_svd_pipe = make_svd_pipeline()
    z_all = final_svd_pipe.fit_transform(texts)
    final_nn = NearestNeighbors(
        n_neighbors=RAG_K, metric="cosine", algorithm="brute"
    ).fit(z_all)

    artifact = {
        "meta": {
            "n_samples": int(len(y)),
            "n_positive": int((y == 1).sum()),
            "n_negative": int((y == 0).sum()),
            "svd_components": SVD_COMPONENTS,
            "rag_k": RAG_K,
            "rag_flag1_share": RAG_FLAG1_SHARE,
            "rag_flag2_share": RAG_FLAG2_SHARE,
            "linear_flag1_proba": LINEAR_FLAG1_PROBA,
            "linear_flag2_proba": LINEAR_FLAG2_PROBA,
            "random_state": RANDOM_STATE,
            "test_size": TEST_SIZE,
            "results": results,
        },
        "tfidf_lr": final_tfidf_lr,
        "svd_lr": final_svd_lr,
        "svd_knn": {
            "pipeline": final_svd_pipe,
            "neighbors": final_nn,
            "y_train": y,
            "k": RAG_K,
        },
    }

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, MODEL_PATH, compress=3)
    print(f"\nМодели сохранены: {MODEL_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
