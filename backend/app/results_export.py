# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jean-Pierre GARNIER (@codeyourweb)
"""The result book of a questionnaire, as a file the author keeps.

Two shapes, one content: a CSV sheet for a spreadsheet, and an A4 PDF that can
be printed and filed. Both list one line per attempt — who, when, which mode,
what score — because that is what a trainer hands over at the end of a period.

The column names follow the interface language: they come from the same
vocabulary as the screen that shows the table (``results.*`` in the locales),
and ``tests/test_results_export.py`` keeps both sides in step.
"""

from __future__ import annotations

import csv
import io
from datetime import date

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .pdf_export import _fonts, _sanitize

#: Column titles, in the twelve interface languages. Kept equal to the keys the
#: web interface uses, so a printed sheet reads like the page it came from.
RESULTS_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "title": "Results",
        "candidate": "Candidate",
        "email": "Email",
        "mode": "Mode",
        "date": "Date",
        "score": "Score",
        "max_score": "Maximum score",
        "answered": "Answered questions",
        "runs": "Runs",
        "best": "Best score",
        "last": "Last attempt",
        "question": "Question",
        "answers_received": "Answers received",
        "correct_answers": "Correct answers",
        "success_rate": "Success rate",
        "live": "Live",
        "solo": "Deferred",
        "empty": "No attempt yet.",
        "empty_answers": "No answer recorded yet.",
        "exported": "exported on {date}",
    },
    "fr": {
        "title": "Résultats",
        "candidate": "Candidat",
        "email": "E-mail",
        "mode": "Mode",
        "date": "Date",
        "score": "Score",
        "max_score": "Score maximal",
        "answered": "Questions traitées",
        "runs": "Passages",
        "best": "Meilleur score",
        "last": "Dernière tentative",
        "question": "Question",
        "answers_received": "Réponses reçues",
        "correct_answers": "Bonnes réponses",
        "success_rate": "Taux de réussite",
        "live": "En direct",
        "solo": "Différé",
        "empty": "Aucune tentative pour le moment.",
        "empty_answers": "Aucune réponse enregistrée pour le moment.",
        "exported": "exporté le {date}",
    },
    "de": {
        "title": "Ergebnisse",
        "candidate": "Teilnehmende/r",
        "email": "E-Mail",
        "mode": "Modus",
        "date": "Datum",
        "score": "Punktestand",
        "max_score": "Höchstpunktzahl",
        "answered": "Beantwortete Fragen",
        "runs": "Durchläufe",
        "best": "Bestes Ergebnis",
        "last": "Letzter Versuch",
        "question": "Frage",
        "answers_received": "Eingegangene Antworten",
        "correct_answers": "Richtige Antworten",
        "success_rate": "Erfolgsquote",
        "live": "Live",
        "solo": "Aufgeschoben",
        "empty": "Noch kein Versuch vorhanden.",
        "empty_answers": "Noch keine Antwort erfasst.",
        "exported": "exportiert am {date}",
    },
    "es": {
        "title": "Resultados",
        "candidate": "Candidato",
        "email": "Correo electrónico",
        "mode": "Modo",
        "date": "Fecha",
        "score": "Puntuación",
        "max_score": "Puntuación máxima",
        "answered": "Preguntas respondidas",
        "runs": "Ejecuciones",
        "best": "Mejor puntuación",
        "last": "Último intento",
        "question": "Pregunta",
        "answers_received": "Respuestas recibidas",
        "correct_answers": "Respuestas correctas",
        "success_rate": "Tasa de acierto",
        "live": "En vivo",
        "solo": "Diferido",
        "empty": "Sin intentos aún.",
        "empty_answers": "Todavía no hay respuestas registradas.",
        "exported": "exportado el {date}",
    },
    "it": {
        "title": "Risultati",
        "candidate": "Candidato",
        "email": "Email",
        "mode": "Modalità",
        "date": "Data",
        "score": "Punteggio",
        "max_score": "Punteggio massimo",
        "answered": "Domande svolte",
        "runs": "Sessioni",
        "best": "Punteggio migliore",
        "last": "Ultimo tentativo",
        "question": "Domanda",
        "answers_received": "Risposte ricevute",
        "correct_answers": "Risposte corrette",
        "success_rate": "Percentuale di successo",
        "live": "In tempo reale",
        "solo": "Differito",
        "empty": "Nessun tentativo effettuato.",
        "empty_answers": "Nessuna risposta registrata per ora.",
        "exported": "esportato il {date}",
    },
    "pt": {
        "title": "Resultados",
        "candidate": "Candidato",
        "email": "E-mail",
        "mode": "Modo",
        "date": "Data",
        "score": "Pontuação",
        "max_score": "Pontuação máxima",
        "answered": "Perguntas respondidas",
        "runs": "Passagens",
        "best": "Melhor pontuação",
        "last": "Última tentativa",
        "question": "Pergunta",
        "answers_received": "Respostas recebidas",
        "correct_answers": "Respostas certas",
        "success_rate": "Taxa de acerto",
        "live": "Em direto",
        "solo": "Diferido",
        "empty": "Ainda não há tentativas.",
        "empty_answers": "Ainda não há respostas registadas.",
        "exported": "exportado em {date}",
    },
    "ru": {
        "title": "Результаты",
        "candidate": "Кандидат",
        "email": "Email",
        "mode": "Режим",
        "date": "Дата",
        "score": "Счёт",
        "max_score": "Максимальный балл",
        "answered": "Отвечено вопросов",
        "runs": "Попытки",
        "best": "Лучший результат",
        "last": "Последняя попытка",
        "question": "Вопрос",
        "answers_received": "Получено ответов",
        "correct_answers": "Правильных ответов",
        "success_rate": "Доля верных ответов",
        "live": "В реальном времени",
        "solo": "Отложенный",
        "empty": "Попыток пока нет.",
        "empty_answers": "Ответов пока не зафиксировано.",
        "exported": "экспортировано {date}",
    },
    "ja": {
        "title": "結果",
        "candidate": "受験者",
        "email": "メールアドレス",
        "mode": "モード",
        "date": "日付",
        "score": "スコア",
        "max_score": "満点",
        "answered": "回答した問題",
        "runs": "実施回数",
        "best": "最高スコア",
        "last": "最終試行",
        "question": "問題",
        "answers_received": "回答数",
        "correct_answers": "正解数",
        "success_rate": "正答率",
        "live": "ライブ",
        "solo": "後日実施",
        "empty": "まだ回答はありません。",
        "empty_answers": "まだ回答は記録されていません。",
        "exported": "{date} に書き出し",
    },
    "zh": {
        "title": "结果",
        "candidate": "考生",
        "email": "电子邮件",
        "mode": "模式",
        "date": "日期",
        "score": "得分",
        "max_score": "满分",
        "answered": "已答题目",
        "runs": "运行次数",
        "best": "最高分",
        "last": "最后一次尝试",
        "question": "题目",
        "answers_received": "收到答案",
        "correct_answers": "正确答案",
        "success_rate": "正确率",
        "live": "实时",
        "solo": "延后",
        "empty": "暂无尝试记录。",
        "empty_answers": "尚无答题记录。",
        "exported": "{date} 导出",
    },
    "hi": {
        "title": "परिणाम",
        "candidate": "उम्मीदवार",
        "email": "ई-मेल",
        "mode": "मोड",
        "date": "दिनांक",
        "score": "स्कोर",
        "max_score": "अधिकतम अंक",
        "answered": "उत्तरित प्रश्न",
        "runs": "प्रयास",
        "best": "सर्वोत्तम स्कोर",
        "last": "अंतिम प्रयास",
        "question": "प्रश्न",
        "answers_received": "प्राप्त उत्तर",
        "correct_answers": "सही उत्तर",
        "success_rate": "सफलता दर",
        "live": "लाइव",
        "solo": "स्व-गति",
        "empty": "अभी कोई प्रयास नहीं।",
        "empty_answers": "अभी कोई उत्तर दर्ज नहीं हुआ।",
        "exported": "{date} को निर्यात",
    },
    "bn": {
        "title": "ফলাফল",
        "candidate": "পরীক্ষার্থী",
        "email": "ই-মেইল",
        "mode": "মোড",
        "date": "তারিখ",
        "score": "স্কোর",
        "max_score": "সর্বোচ্চ স্কোর",
        "answered": "উত্তর দেওয়া প্রশ্ন",
        "runs": "অংশগ্রহণ",
        "best": "সেরা স্কোর",
        "last": "সর্বশেষ প্রয়াস",
        "question": "প্রশ্ন",
        "answers_received": "প্রাপ্ত উত্তর",
        "correct_answers": "সঠিক উত্তর",
        "success_rate": "সফলতার হার",
        "live": "লাইভ",
        "solo": "স্ব-গতি",
        "empty": "এখনো কোনো প্রয়াস নেই।",
        "empty_answers": "এখনও কোনো উত্তর নথিভুক্ত হয়নি।",
        "exported": "{date} তারিখে রপ্তানি",
    },
    "ar": {
        "title": "النتائج",
        "candidate": "المرشح",
        "email": "البريد الإلكتروني",
        "mode": "الوضع",
        "date": "التاريخ",
        "score": "النتيجة",
        "max_score": "الدرجة القصوى",
        "answered": "الأسئلة المجابة",
        "runs": "مرات الخوض",
        "best": "أفضل نتيجة",
        "last": "آخر محاولة",
        "question": "سؤال",
        "answers_received": "الأجوبة المستلمة",
        "correct_answers": "الأجوبة الصحيحة",
        "success_rate": "نسبة النجاح",
        "live": "مباشر",
        "solo": "مؤجل",
        "empty": "لا توجد محاولات حتى الآن.",
        "empty_answers": "لم تُسجَّل أي إجابة بعد.",
        "exported": "تم التصدير في {date}",
    },
}


def labels_for(language: str) -> dict[str, str]:
    return RESULTS_LABELS.get((language or "en")[:2], RESULTS_LABELS["en"])


def _candidate_name(attempt: dict) -> str:
    """The name the author will recognise, plus the pseudo when it differs.

    A signed-in participant keeps their account name in the book — the author
    must know who sat the test — but the name they chose for the run is kept
    beside it, because that is what they were told would appear.
    """
    account = str(attempt.get("candidate") or attempt.get("nickname") or "")
    chosen = str(attempt.get("nickname") or "")
    if chosen and account and chosen.strip().lower() != account.strip().lower():
        return f"{account} ({chosen})"[:120]
    return account


def _stamp(value) -> str:
    """A date a reader can sort and a spreadsheet can parse."""
    if not value:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value)[:16].replace("T", " ")


def _sheet_csv(header: list[str], rows: list[list], *, empty_note: str) -> bytes:
    """One table, semicolon-separated, in the dialect Excel expects in French."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    if not rows:
        writer.writerow([empty_note])
    # A byte-order mark: without it Excel opens the file in the system code page
    # and every accented name of a class list comes out mangled.
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def _sheet_pdf(
    *,
    quiz_title: str,
    header: list[str],
    rows: list[list],
    widths: list[float],
    language: str,
    footer: str,
    empty_note: str,
) -> bytes:
    """One table on A4, for a binder or a staff meeting."""
    labels = labels_for(language)
    body_font, bold_font, _italic, _mono = _fonts()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=_sanitize(quiz_title)[:120],
        author="OpenLearn",
    )
    title_style = ParagraphStyle(
        "ResultsTitle", fontName=bold_font, fontSize=16, leading=20, spaceAfter=2
    )
    meta_style = ParagraphStyle(
        "ResultsMeta", fontName=body_font, fontSize=9, leading=13, textColor=colors.HexColor("#555555")
    )
    head_style = ParagraphStyle("ResultsHead", fontName=bold_font, fontSize=8.5, leading=11)
    cell_style = ParagraphStyle("ResultsCell", fontName=body_font, fontSize=8.5, leading=11)

    story: list = [Paragraph(_sanitize(quiz_title)[:120], title_style)]
    exported = labels["exported"].format(date=date.today().isoformat())
    story.append(Paragraph(f"{exported}{(' · ' + footer) if footer else ''}", meta_style))
    story.append(Spacer(1, 8))

    if not rows:
        story.append(Paragraph(_sanitize(empty_note), meta_style))
    else:
        table_rows = [[Paragraph(_sanitize(str(cell))[:220], head_style) for cell in header]]
        for row in rows:
            table_rows.append(
                [Paragraph(_sanitize(str(cell))[:220], cell_style) for cell in row]
            )
        table = Table(table_rows, colWidths=[width * mm for width in widths], repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f8")),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#9aa7b8")),
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c9d2de")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f7f9fc")]),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.append(table)
    doc.build(story)
    return buffer.getvalue()


def _mode_label(attempt: dict, labels: dict[str, str]) -> str:
    return labels["live"] if attempt.get("mode") == "live" else labels["solo"]


def attempts_csv(*, quiz_title: str, attempts: list[dict], language: str = "en") -> bytes:
    """One line per attempt, in the interface language, readable by Excel."""
    labels = labels_for(language)
    return _sheet_csv(
        [labels["candidate"], labels["email"], labels["mode"], labels["date"], labels["score"], labels["max_score"], labels["answered"]],
        [
            [
                _candidate_name(attempt),
                attempt.get("email") or "",
                _mode_label(attempt, labels),
                _stamp(attempt.get("started_at")),
                attempt.get("score", 0),
                attempt.get("max_score", 0),
                attempt.get("answered", 0),
            ]
            for attempt in attempts
        ],
        empty_note=labels["empty"],
    )


def attempts_pdf(
    *,
    quiz_title: str,
    attempts: list[dict],
    language: str = "en",
    footer: str = "",
) -> bytes:
    """The same table on A4, for a binder or a staff meeting."""
    labels = labels_for(language)
    return _sheet_pdf(
        quiz_title=quiz_title,
        header=[labels[key] for key in ("candidate", "email", "mode", "date", "score", "max_score", "answered")],
        rows=[
            [
                _candidate_name(attempt),
                attempt.get("email") or "",
                _mode_label(attempt, labels),
                _stamp(attempt.get("started_at")),
                attempt.get("score", 0),
                attempt.get("max_score", 0),
                attempt.get("answered", 0),
            ]
            for attempt in attempts
        ],
        widths=[46, 42, 20, 26, 15, 18, 22],
        language=language,
        footer=footer,
        empty_note=labels["empty"],
    )


def candidates_csv(*, candidates: list[dict], language: str = "en") -> bytes:
    """One line per candidate: how many runs, the best of them, and when.

    The attempt sheet lists every run; this one answers the question a trainer
    asks at the end of a period — who reached what, and how many tries it took.
    """
    labels = labels_for(language)
    return _sheet_csv(
        [labels["candidate"], labels["email"], labels["runs"], labels["best"], labels["max_score"], labels["last"]],
        [
            [
                _candidate_name(item),
                item.get("email") or "",
                item.get("runs", 0),
                item.get("best_score", 0),
                item.get("max_score", 0),
                _stamp(item.get("last_at")),
            ]
            for item in candidates
        ],
        empty_note=labels["empty"],
    )


def candidates_pdf(
    *, quiz_title: str, candidates: list[dict], language: str = "en", footer: str = ""
) -> bytes:
    labels = labels_for(language)
    return _sheet_pdf(
        quiz_title=quiz_title,
        header=[labels[key] for key in ("candidate", "email", "runs", "best", "max_score", "last")],
        rows=[
            [
                _candidate_name(item),
                item.get("email") or "",
                item.get("runs", 0),
                item.get("best_score", 0),
                item.get("max_score", 0),
                _stamp(item.get("last_at")),
            ]
            for item in candidates
        ],
        widths=[44, 38, 22, 22, 22, 28],
        language=language,
        footer=footer,
        empty_note=labels["empty"],
    )


def questions_csv(*, questions: list[dict], language: str = "en") -> bytes:
    """One line per question, with the share of the group that answered it right.

    ``questions`` carries, per position: the wording already reduced to plain
    text, how many answers were received, how many were correct, and the rate in
    per cent — ``None`` when nobody has answered that question yet.
    """
    labels = labels_for(language)
    return _sheet_csv(
        [labels["question"], labels["answers_received"], labels["correct_answers"], labels["success_rate"]],
        [
            [
                f"{item.get('position')}. {item.get('text') or ''}"[:220],
                item.get("given", 0),
                item.get("correct", 0),
                f"{item['rate']} %" if item.get("rate") is not None else "",
            ]
            for item in questions
        ],
        empty_note=labels["empty_answers"],
    )


def questions_pdf(
    *, quiz_title: str, questions: list[dict], language: str = "en", footer: str = ""
) -> bytes:
    labels = labels_for(language)
    return _sheet_pdf(
        quiz_title=quiz_title,
        header=[labels[key] for key in ("question", "answers_received", "correct_answers", "success_rate")],
        rows=[
            [
                f"{item.get('position')}. {item.get('text') or ''}"[:220],
                item.get("given", 0),
                item.get("correct", 0),
                f"{item['rate']} %" if item.get("rate") is not None else "",
            ]
            for item in questions
        ],
        widths=[100, 26, 26, 26],
        language=language,
        footer=footer,
        empty_note=labels["empty_answers"],
    )
