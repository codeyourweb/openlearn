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
        "live": "Live",
        "solo": "Deferred",
        "exported": "exported on {date}",
        "empty": "No attempt yet.",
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
        "live": "En direct",
        "solo": "Différé",
        "exported": "exporté le {date}",
        "empty": "Aucune tentative pour le moment.",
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
        "live": "Live",
        "solo": "Aufgeschoben",
        "exported": "exportiert am {date}",
        "empty": "Noch kein Versuch.",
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
        "live": "En vivo",
        "solo": "Diferido",
        "exported": "exportado el {date}",
        "empty": "Todavía no hay intentos.",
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
        "live": "In tempo reale",
        "solo": "Differito",
        "exported": "esportato il {date}",
        "empty": "Nessun tentativo per ora.",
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
        "live": "Em direto",
        "solo": "Diferido",
        "exported": "exportado em {date}",
        "empty": "Ainda não há tentativas.",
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
        "live": "В реальном времени",
        "solo": "Отложенный",
        "exported": "экспортировано {date}",
        "empty": "Попыток пока нет.",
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
        "live": "ライブ",
        "solo": "後日実施",
        "exported": "{date} に書き出し",
        "empty": "まだ受験記録がありません。",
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
        "live": "实时",
        "solo": "延后",
        "exported": "{date} 导出",
        "empty": "尚无作答记录。",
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
        "live": "लाइव",
        "solo": "स्व-गति",
        "exported": "{date} को निर्यात",
        "empty": "अभी कोई प्रयास नहीं।",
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
        "live": "লাইভ",
        "solo": "স্ব-গতি",
        "exported": "{date} তারিখে রপ্তানি",
        "empty": "এখনও কোনো প্রচেষ্টা নেই।",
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
        "live": "مباشر",
        "solo": "مؤجل",
        "exported": "تم التصدير في {date}",
        "empty": "لا توجد محاولات بعد.",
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


def attempts_csv(*, quiz_title: str, attempts: list[dict], language: str = "en") -> bytes:
    """One line per attempt, in the interface language, readable by Excel."""
    labels = labels_for(language)
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(
        [
            labels["candidate"],
            labels["email"],
            labels["mode"],
            labels["date"],
            labels["score"],
            labels["max_score"],
            labels["answered"],
        ]
    )
    for attempt in attempts:
        writer.writerow(
            [
                _candidate_name(attempt),
                attempt.get("email") or "",
                labels["live"] if attempt.get("mode") == "live" else labels["solo"],
                _stamp(attempt.get("started_at")),
                attempt.get("score", 0),
                attempt.get("max_score", 0),
                attempt.get("answered", 0),
            ]
        )
    if not attempts:
        writer.writerow([labels["empty"]])
    # A byte-order mark: without it Excel opens the file in the system code page
    # and every accented name of a class list comes out mangled.
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def attempts_pdf(
    *,
    quiz_title: str,
    attempts: list[dict],
    language: str = "en",
    footer: str = "",
) -> bytes:
    """The same table on A4, for a binder or a staff meeting."""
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

    head = [
        Paragraph(labels[key], head_style)
        for key in ("candidate", "email", "mode", "date", "score", "max_score", "answered")
    ]
    rows = [head]
    for attempt in attempts:
        rows.append(
            [
                Paragraph(_sanitize(_candidate_name(attempt))[:80], cell_style),
                Paragraph(_sanitize(str(attempt.get("email") or ""))[:80], cell_style),
                Paragraph(labels["live"] if attempt.get("mode") == "live" else labels["solo"], cell_style),
                Paragraph(_stamp(attempt.get("started_at")), cell_style),
                Paragraph(str(attempt.get("score", 0)), cell_style),
                Paragraph(str(attempt.get("max_score", 0)), cell_style),
                Paragraph(str(attempt.get("answered", 0)), cell_style),
            ]
        )
    if not attempts:
        story.append(Paragraph(labels["empty"], meta_style))
    else:
        table = Table(rows, colWidths=[46 * mm, 42 * mm, 20 * mm, 26 * mm, 15 * mm, 18 * mm, 22 * mm], repeatRows=1)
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
