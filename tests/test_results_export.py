# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jean-Pierre GARNIER (@codeyourweb)
"""The result book leaves the screen: a CSV sheet, a printable PDF.

An author who runs a questionnaire over a period must be able to *keep* its
results — digitally in a spreadsheet, or on paper in a binder. Both exports are
the same list of attempts, so both are checked here: the columns, the language
they speak, the separator Excel expects, the accents of a class list, and the
fact that nobody but the author may download them.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from conftest import (
    answer_key,
    csrf_headers,
    login_user,
    publish_quiz,
    question_payload,
    quiz_payload,
    register_user,
)
from pypdf import PdfReader

from app.results_export import RESULTS_LABELS

LOCALES = Path(__file__).resolve().parents[1] / "frontend" / "js"

#: Which interface key each column title must equal, language by language.
COLUMN_KEYS = {
    "candidate": "results.candidate",
    "email": "common.email",
    "mode": "results.mode",
    "score": "common.score",
    "live": "results.live",
    "solo": "results.solo",
    "title": "results.title",
    "date": "results.date",
    "answered": "results.answered",
    "max_score": "results.max_score",
    "runs": "results.runs",
    "best": "results.best",
    "last": "results.last",
    "question": "results.question",
    "answers_received": "results.answers_received",
    "correct_answers": "results.correct_answers",
    "success_rate": "results.success_rate",
}


def _locale_source(language: str) -> str:
    if language == "en":
        return (LOCALES / "i18n.js").read_text(encoding="utf-8")
    return (LOCALES / "locales" / f"{language}.js").read_text(encoding="utf-8")


def _locale_value(source: str, key: str) -> str | None:
    match = re.search(rf'"{re.escape(key)}": (".*?"),\n', source)
    return json.loads(match.group(1)) if match else None


def _quiz(client, *, title="Vérification des connaissances", attempts=0):
    payload = quiz_payload(title=title, public=True, questions=[question_payload()])
    payload["max_attempts"] = attempts
    response = client.post("/api/v1/quizzes", json=payload, headers=csrf_headers(client))
    assert response.status_code == 201, response.text
    return response.json()


def _attempt(client, quiz_id: int, nickname: str) -> dict:
    response = client.post(
        f"/api/v1/quizzes/{quiz_id}/sessions",
        json={"mode": "solo", "nickname": nickname},
        headers=csrf_headers(client),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _run(client, quiz: dict, *, nickname: str = "", right: bool = True) -> dict:
    """Sit the questionnaire once and answer the question, right or wrong."""
    created = client.post(
        f"/api/v1/quizzes/{quiz['id']}/sessions",
        json={"mode": "solo", "nickname": nickname},
        headers=csrf_headers(client),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    code = body["session"]["code"]
    token = body["participant"]["token"]
    state = client.get(f"/api/v1/sessions/{code}/state", headers={"x-participant-token": token}).json()
    keys = answer_key(state["question"], quiz)
    answered = client.post(
        f"/api/v1/sessions/{code}/answers",
        json={"question_id": state["question"]["id"], "option_ids": keys["correct" if right else "wrong"]},
        headers={**csrf_headers(client), "x-participant-token": token},
    )
    assert answered.status_code == 201, answered.text
    return body


def test_the_author_downloads_a_csv_sheet_of_every_attempt(client):
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    register_user(client, "candidate@example.com", display_name="Camille Régnier")
    _attempt(client, quiz["id"], "Camille Régnier")

    login_user(client, "owner@example.com")
    response = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=fr")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["content-disposition"].endswith('.csv"')

    # The byte-order mark is what keeps Excel from mangling "Régnier".
    assert response.content.startswith(b"\xef\xbb\xbf")
    text = response.content.decode("utf-8-sig")
    header, *rows = text.strip().splitlines()
    assert header.split(";") == [
        "Candidat",
        "E-mail",
        "Mode",
        "Date",
        "Score",
        "Score maximal",
        "Questions traitées",
    ]
    assert len(rows) == 1
    cells = rows[0].split(";")
    assert cells[0].startswith("Camille Régnier")
    assert cells[1] == "candidate@example.com"
    assert cells[2] == "Différé"


def test_the_pseudo_chosen_for_a_solo_run_reaches_the_result_book(client):
    """The author reads the name the participant typed, next to the account."""
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    register_user(client, "candidate@example.com", display_name="Camille Régnier")
    _attempt(client, quiz["id"], "Cam-R")

    login_user(client, "owner@example.com")
    text = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=fr").content.decode("utf-8-sig")
    assert "Camille Régnier (Cam-R)" in text


def test_the_sheet_speaks_the_language_of_the_interface(client):
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])
    register_user(client, "candidate@example.com")
    _attempt(client, quiz["id"], "Ada")

    login_user(client, "owner@example.com")
    german = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=de").content.decode("utf-8-sig")
    assert german.splitlines()[0].startswith("Teilnehmende/r;E-Mail;Modus;Datum;")

    italian = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=it").content.decode("utf-8-sig")
    assert "Modalità" in italian.splitlines()[0]


def test_the_pdf_carries_the_names_and_opens_as_a_document(client):
    register_user(client, "owner@example.com")
    quiz = _quiz(client, title="Vérification période 1 AE/BP2")
    publish_quiz(client, quiz["id"])
    register_user(client, "candidate@example.com", display_name="Zoé Muller")
    _attempt(client, quiz["id"], "Zoé Muller")

    login_user(client, "owner@example.com")
    response = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.pdf?lang=fr")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-")

    reader = PdfReader(io.BytesIO(response.content))
    # A column title may wrap over two lines: compare on a flattened text.
    text = " ".join(
        " ".join((page.extract_text() or "").split()) for page in reader.pages
    )
    assert "Vérification période 1 AE/BP2" in text
    assert "Zoé Muller" in text
    assert "Score maximal" in text


def test_an_empty_result_book_says_so_instead_of_an_empty_page(client):
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    login_user(client, "owner@example.com")
    sheet = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=fr").content.decode("utf-8-sig")
    assert "Aucune tentative pour le moment." in sheet
    document = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.pdf?lang=en")
    assert document.status_code == 200
    text = " ".join(
        " ".join((page.extract_text() or "").split())
        for page in PdfReader(io.BytesIO(document.content)).pages
    )
    assert "No attempt yet." in text


@pytest.mark.parametrize("path", ["attempts.csv", "attempts.pdf"])
def test_only_the_author_may_download_the_results(client, path):
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    register_user(client, "candidate@example.com")
    refused = client.get(f"/api/v1/quizzes/{quiz['id']}/{path}")
    assert refused.status_code == 403

    client.cookies.clear()
    anonymous = client.get(f"/api/v1/quizzes/{quiz['id']}/{path}")
    assert anonymous.status_code in (401, 403)


def test_the_unknown_quiz_is_not_found_rather_than_forbidden(client):
    register_user(client, "owner@example.com")
    for path in ("attempts.csv", "attempts.pdf"):
        assert client.get(f"/api/v1/quizzes/9999/{path}").status_code == 404


def test_the_export_labels_are_the_interface_vocabulary():
    """Twelve languages, one vocabulary: no column title invented on the server."""
    assert set(RESULTS_LABELS) == {"en", "fr", "de", "es", "it", "pt", "ru", "ja", "zh", "hi", "bn", "ar"}
    for language, labels in RESULTS_LABELS.items():
        source = _locale_source(language)
        for column, key in COLUMN_KEYS.items():
            assert labels[column] == _locale_value(source, key), (language, column, key)
        for key in ("exported", "empty", "empty_answers"):
            assert labels[key].strip(), (language, key)


def test_the_question_sheet_gives_the_success_rate_of_each_question(client):
    """The figure a trainer needs after the test: what the group missed."""
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    register_user(client, "one@example.com", display_name="Ada")
    _run(client, quiz, right=True)
    client.cookies.clear()
    register_user(client, "two@example.com", display_name="Blaise")
    _run(client, quiz, right=False)

    login_user(client, "owner@example.com")
    response = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=fr&view=questions")
    assert response.status_code == 200, response.text
    text = response.content.decode("utf-8-sig")
    header, *rows = text.strip().splitlines()
    assert header.split(";") == ["Question", "Réponses reçues", "Bonnes réponses", "Taux de réussite"]
    assert rows[0].split(";") == ["1. What is the answer?", "2", "1", "50 %"]


def test_a_question_nobody_answered_shows_no_rate_at_all(client):
    """An empty figure is not 0 %: the question has not been sat, not failed."""
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    login_user(client, "owner@example.com")
    text = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=fr&view=questions").content.decode("utf-8-sig")
    row = text.strip().splitlines()[1]
    assert row.split(";") == ["1. What is the answer?", "0", "0", ""]


def test_the_candidate_sheet_folds_the_runs_into_one_line_per_person(client):
    """Two attempts, one candidate: the best score, and how many tries it took."""
    register_user(client, "owner@example.com")
    quiz = _quiz(client, attempts=0)
    publish_quiz(client, quiz["id"])

    register_user(client, "one@example.com", display_name="Camille Régnier")
    _run(client, quiz, nickname="Cam", right=False)
    _run(client, quiz, nickname="Cam", right=True)

    login_user(client, "owner@example.com")
    text = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?lang=fr&view=candidates").content.decode("utf-8-sig")
    header, *rows = text.strip().splitlines()
    assert header.split(";") == [
        "Candidat",
        "E-mail",
        "Passages",
        "Meilleur score",
        "Score maximal",
        "Dernière tentative",
    ]
    assert len(rows) == 1, rows
    cells = rows[0].split(";")
    assert cells[0] == "Camille Régnier (Cam)"
    assert cells[2] == "2"
    assert cells[3] == "100"
    assert cells[4] == "100"


def test_the_two_new_sheets_open_as_documents(client):
    register_user(client, "owner@example.com")
    quiz = _quiz(client, title="Vérification période 1")
    publish_quiz(client, quiz["id"])
    register_user(client, "one@example.com", display_name="Zoé Muller")
    _run(client, quiz)

    login_user(client, "owner@example.com")
    for view, expected in (("candidates", "Passages"), ("questions", "Réponses reçues")):
        response = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.pdf?lang=fr&view={view}")
        assert response.status_code == 200, (view, response.text)
        assert response.content.startswith(b"%PDF-")
        text = " ".join(
            " ".join((page.extract_text() or "").split()) for page in PdfReader(io.BytesIO(response.content)).pages
        )
        # A narrow column may break a word over two lines: compare without spaces.
        flat = "".join(text.split())
        assert "".join(expected.split()) in flat, (view, text)
        assert "Vérificationpériode1" in flat


def test_each_sheet_is_named_after_its_content(client):
    """Two downloads of the same day must not overwrite each other."""
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    login_user(client, "owner@example.com")
    attempts = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv").headers["content-disposition"]
    questions = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?view=questions").headers["content-disposition"]
    assert "-questions-" in questions
    assert "-questions-" not in attempts
    assert "-candidates-" in client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?view=candidates").headers["content-disposition"]


def test_an_unknown_sheet_is_refused_with_the_list(client):
    register_user(client, "owner@example.com")
    quiz = _quiz(client)
    publish_quiz(client, quiz["id"])

    login_user(client, "owner@example.com")
    refused = client.get(f"/api/v1/quizzes/{quiz['id']}/attempts.csv?view=everything")
    assert refused.status_code == 422
    assert "attempts, candidates, questions" in refused.json()["detail"]
