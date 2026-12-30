// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Jean-Pierre GARNIER (@codeyourweb)
/* Turning a failed request into a sentence the visitor can act on.

   The API answers in English, which is right for a documented endpoint and
   wrong in a French toast. A 429 is the one case where the server knows
   something the interface must repeat — how long to wait — so it is told in the
   reader's language and with the delay the Retry-After header carried. */

import { t } from "./i18n.js";

export function explainError(error, fallback = "") {
  if (!error) return fallback;
  if (error.status === 429) {
    const seconds = Math.max(0, Number(error.retryAfter) || 0);
    if (seconds >= 90) return t("error.rate_limited_minutes", { n: Math.ceil(seconds / 60) });
    if (seconds > 0) return t("error.rate_limited_wait", { n: seconds });
    return t("error.rate_limited");
  }
  // A refusal can name the question it is about (an answer key nobody can
  // play): the sentence then belongs to the interface, not to the API.
  const detail = error.detail;
  if (detail && typeof detail === "object" && detail.code) {
    if (detail.code === "answer_key_all_correct") {
      return t("editor.answer_key_all_correct", { n: detail.question });
    }
    if (detail.code === "answer_key_no_correct") {
      return t("editor.answer_key_no_correct", { n: detail.question });
    }
    if (detail.code === "ai_story_too_long") {
      return t("adv_new.too_long");
    }
    return detail.message || fallback;
  }
  return detail || fallback;
}
