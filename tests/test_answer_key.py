# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jean-Pierre GARNIER (@codeyourweb)
"""Answer keys: what a draft may keep, and what may not go live.

Amandine hit "Value error, At least one answer must be wrong." while publishing
a thirty-five question paper. The refusal was right — her eighteenth question
had all four answers ticked — but it said nothing about which question, came
back from a request model that also blocked ordinary saves and even copies of
the quiz, and the front end could only repeat the bare sentence.
"""

from __future__ import annotations

from tests.conftest import create_quiz, csrf_headers, question_payload, quiz_payload, register_user


def all_correct_payload(*, title: str = "All answers are right") -> dict:
    return quiz_payload(
        title,
        questions=[
            question_payload("Question one?"),
            question_payload(
                "Which are the keys of an engaging session?",
                [("Pace", True), ("Logical progression", True), ("Marked out space", True)],
            ),
        ],
    )


def empty_key_payload() -> dict:
    return quiz_payload(
        "No answer is right",
        questions=[question_payload("Question one?", [("A", False), ("B", False)])],
    )


def test_a_question_with_every_answer_ticked_can_still_be_saved(client):
    """A draft is a workshop: unfinished keys wait for the author."""
    register_user(client)
    quiz = create_quiz(client, all_correct_payload())
    assert quiz["status"] == "draft"
    assert len(quiz["questions"][1]["options"]) == 3


def test_publication_refuses_an_all_correct_key_and_names_the_question(client):
    register_user(client)
    quiz = create_quiz(client, all_correct_payload())
    refused = client.post(
        f"/api/v1/quizzes/{quiz['id']}/publish",
        json={"note": "", "visibility": "private"},
        headers=csrf_headers(client),
    )
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail["code"] == "answer_key_all_correct"
    # Second question of the paper: she can find it without reading a traceback.
    assert detail["question"] == 2
    assert "engaging session" in detail["title"]
    # Entities are decoded: the author must read her own question, not markup.
    assert "&nbsp;" not in detail["title"] and "\xa0" not in detail["title"]


def test_publication_refuses_a_key_with_no_correct_answer(client):
    register_user(client)
    quiz = create_quiz(client, empty_key_payload())
    refused = client.post(
        f"/api/v1/quizzes/{quiz['id']}/publish",
        json={"note": "", "visibility": "private"},
        headers=csrf_headers(client),
    )
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "answer_key_no_correct"
    assert refused.json()["detail"]["question"] == 1


def test_an_unpublishable_draft_can_still_be_duplicated(client):
    """Her second request: copying a draft must not inherit the publication gate."""
    register_user(client)
    quiz = create_quiz(client, all_correct_payload())
    copy = client.post(f"/api/v1/quizzes/{quiz['id']}/duplicate", headers=csrf_headers(client))
    assert copy.status_code == 201, copy.text
    body = copy.json()
    assert body["id"] != quiz["id"]
    assert body["status"] == "draft"
    assert body["title"].endswith("(copy)")
    assert len(body["questions"]) == 2
    assert sum(1 for option in body["questions"][1]["options"] if option["is_correct"]) == 3


def test_a_poll_is_exempt_from_the_answer_key_rule(client):
    register_user(client)
    payload = quiz_payload(
        "Poll",
        questions=[question_payload("Which day suits you?", [("Monday", False), ("Tuesday", False)])],
    )
    payload["mode"] = "poll"
    quiz = create_quiz(client, payload)
    published = client.post(
        f"/api/v1/quizzes/{quiz['id']}/publish",
        json={"note": "", "visibility": "private"},
        headers=csrf_headers(client),
    )
    assert published.status_code == 200, published.text
    assert published.json()["status"] == "private"
