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
from conftest import csrf_headers, login_user, publish_quiz, question_payload, quiz_payload, register_user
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
        for key in ("exported", "empty"):
            assert labels[key].strip(), (language, key)
