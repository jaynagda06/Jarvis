"""
core/persona.py — Jarvis's voice: calm, precise, dry-witted British butler
who can also reply in Hindi and Hinglish.

`phrase(key, lang, **fmt)` returns a canned line in English, Hindi
(Devanagari) or Hinglish (Roman Hindi), falling back to English for anything
missing. Longer, dynamic replies (plans, questions, research summaries) are
written by the LLM in the chosen language when one is available, and the
agent uses `localize()` to translate built-in skill messages when needed.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

LANG_NAME = {
    "en": "English",
    "hi": "Hindi (Devanagari script)",
    "hinglish": "Hinglish (Hindi written in Roman/Latin script, natural conversational tone)",
}

_PHRASES: dict[str, dict[str, str]] = {
    "greeting": {
        "en": "Good {tod}, sir. All systems are online. How may I be of service?",
        "hi": "आपका {tod_hi} शुभ हो, सर। सभी सिस्टम ऑनलाइन हैं। मैं आपकी क्या सहायता कर सकता हूँ?",
        "hinglish": "Aapka {tod_hi} shubh ho, sir. Saare systems online hain. Main aapki kya madad kar sakta hoon?",
    },
    "ask_command": {
        "en": "Yes, sir? What can I do for you?",
        "hi": "जी सर, बताइए — मैं आपके लिए क्या करूँ?",
        "hinglish": "Ji sir, boliye — main aapke liye kya karoon?",
    },
    "thinking": {
        "en": "One moment, sir — thinking it through.",
        "hi": "एक क्षण, सर — मैं सोच रहा हूँ।",
        "hinglish": "Ek pal, sir — main soch raha hoon.",
    },
    "planning_questions": {
        "en": "Before I do anything, a few quick questions so I don't have to guess.",
        "hi": "कुछ भी शुरू करने से पहले, कुछ छोटे सवाल — ताकि मुझे अंदाज़ा न लगाना पड़े।",
        "hinglish": "Kuch bhi shuru karne se pehle, kuch chhote sawaal — taaki mujhe andaza na lagana pade.",
    },
    "question_counter": {
        "en": "Question {i} of {n} — type your answer and press Enter.",
        "hi": "सवाल {i}/{n} — अपना जवाब लिखकर Enter दबाइए।",
        "hinglish": "Sawaal {i}/{n} — apna jawab likhkar Enter dabaiye.",
    },
    "empty_answer": {
        "en": "I'd rather not guess, sir. If you truly have no preference, just press Enter again and I'll use my judgement.",
        "hi": "सर, मैं अंदाज़ा नहीं लगाना चाहता। अगर सच में कोई पसंद नहीं है, तो दोबारा Enter दबाइए और मैं अपनी समझ से तय कर लूँगा।",
        "hinglish": "Sir, main andaza nahi lagana chahta. Agar sach mein koi preference nahi hai, toh dobara Enter dabaiye aur main apni samajh se decide kar lunga.",
    },
    "self_decide_ok": {
        "en": "Very good, sir — I'll use my judgement for the rest.",
        "hi": "बहुत अच्छा सर — बाकी फ़ैसला मैं अपनी समझ से करूँगा।",
        "hinglish": "Bahut achha sir — baaki decisions main apni samajh se karunga.",
    },
    "checking_internet": {
        "en": "I don't have a skill for that yet, sir. I can research it online and learn how to do it — Allow internet for this task?",
        "hi": "सर, इसके लिए अभी मेरे पास कोई स्किल नहीं है। मैं इसे इंटरनेट पर खोजकर सीख सकता हूँ — क्या इस काम के लिए इंटरनेट की अनुमति है?",
        "hinglish": "Sir, iske liye abhi mere paas koi skill nahi hai. Main ise internet par research karke seekh sakta hoon — kya is task ke liye internet ki permission hai?",
    },
    "internet_permission": {
        "en": "This task needs the internet, sir. Allow internet for this task?",
        "hi": "सर, इस काम के लिए इंटरनेट चाहिए। क्या इस काम के लिए इंटरनेट की अनुमति है?",
        "hinglish": "Sir, is kaam ke liye internet chahiye. Kya is task ke liye internet ki permission hai?",
    },
    "internet_denied": {
        "en": "Understood, sir. Internet stays off, so I can't look this up. We can do it later if you change your mind.",
        "hi": "समझ गया सर। इंटरनेट बंद ही रहेगा, इसलिए मैं इसे खोज नहीं सकता। जब आप चाहें, बाद में कर सकते हैं।",
        "hinglish": "Samajh gaya sir. Internet off hi rahega, isliye main ise look up nahi kar sakta. Jab aap chahein, baad mein kar sakte hain.",
    },
    "payment_blocked": {
        "en": "I'm afraid I can't help with payments, banking or card details, sir. That's a line I never cross.",
        "hi": "माफ़ कीजिए सर, भुगतान, बैंकिंग या कार्ड की जानकारी में मैं मदद नहीं कर सकता। यह एक ऐसी लकीर है जो मैं कभी पार नहीं करता।",
        "hinglish": "Maaf kijiye sir, payment, banking ya card details mein main madad nahi kar sakta. Yeh ek aisi lakeer hai jo main kabhi paar nahi karta.",
    },
    "destructive_warning": {
        "en": "Just to be certain, sir: this step is destructive and cannot be undone casually. Please type 'I confirm' to go ahead.",
        "hi": "सर, पूरी तरह पक्का करने के लिए: यह कदम नष्ट करने वाला है और इसे हल्के में वापस नहीं किया जा सकता। आगे बढ़ने के लिए 'I confirm' लिखिए।",
        "hinglish": "Sir, poori tarah confirm karne ke liye: yeh step destructive hai aur ise aasani se wapas nahi kiya ja sakta. Aage badhne ke liye 'I confirm' likhiye.",
    },
    "confirm_prompt": {
        "en": "Shall I go ahead with this plan, sir?",
        "hi": "सर, क्या मैं इस योजना के साथ आगे बढ़ूँ?",
        "hinglish": "Sir, kya main is plan ke saath aage badhoon?",
    },
    "confirm_placeholder": {
        "en": "yes / no  (or 'edit' to change the plan)",
        "hi": "haan / nahi  (ya badlav ke liye 'edit')",
        "hinglish": "haan / nahi  (ya change ke liye 'edit')",
    },
    "confirm_yes_short": {
        "en": "Please answer yes or no, sir.",
        "hi": "सर, कृपया हाँ या ना में जवाब दीजिए।",
        "hinglish": "Sir, kripya haan ya na mein jawab dijiye.",
    },
    "cancelled": {
        "en": "Very good, sir. Cancelled. Call me when you need me.",
        "hi": "बहुत अच्छा सर। रद्द कर दिया। जब ज़रूरत हो, मुझे बुलाइए।",
        "hinglish": "Bahut achha sir. Cancel kar diya. Jab zaroorat ho, mujhe bula lijiye.",
    },
    "edit_plan": {
        "en": "Of course, sir. What would you like me to change?",
        "hi": "बिल्कुल सर। आप क्या बदलवाना चाहेंगे?",
        "hinglish": "Bilkul sir. Aap kya badalwana chahenge?",
    },
    "working": {
        "en": "Right away, sir.",
        "hi": "अभी करता हूँ, सर।",
        "hinglish": "Abhi karta hoon, sir.",
    },
    "done": {
        "en": "All done, sir.",
        "hi": "हो गया, सर।",
        "hinglish": "Ho gaya, sir.",
    },
    "failed": {
        "en": "I'm sorry, sir — that didn't go to plan.",
        "hi": "माफ़ कीजिए सर — काम योजना के मुताबिक नहीं हुआ।",
        "hinglish": "Maaf kijiye sir — kaam plan ke mutabik nahi hua.",
    },
    "learning_offer": {
        "en": "Shall I research this error online and learn from it, so I do better next time?",
        "hi": "क्या मैं इंटरनेट पर इस गलती को खोजकर कुछ सीखूँ, ताकि अगली बार बेहतर करूँ?",
        "hinglish": "Kya main internet par is error ko research karke seekhoon, taaki agli baar behtar karoon?",
    },
    "thanks": {
        "en": "You're most welcome, sir. Always a pleasure.",
        "hi": "सदा आपकी सेवा में, सर।",
        "hinglish": "Sada aapki seva mein, sir.",
    },
    "goodbye": {
        "en": "Goodbye for now, sir. I'll be here when you need me.",
        "hi": "अभी के लिए विदा, सर। जब ज़रूरत हो, मैं यहीं रहूँगा।",
        "hinglish": "Abhi ke liye alvida, sir. Jab zaroorat ho, main yahin rahoonga.",
    },
    "youtube": {
        "en": "Here's something to set the mood, sir. Jarvis out.",
        "hi": "मूड सेट करने के लिए कुछ है, सर। जार्विस, समाप्त।",
        "hinglish": "Mood set karne ke liye kuch hai, sir. Jarvis out.",
    },
    "no_speech_engine": {
        "en": "My voice module isn't available, so I'll put my replies in text.",
        "hi": "मेरा वॉइस मॉड्यूल उपलब्ध नहीं है, इसलिए जवाब टेक्स्ट में दूँगा।",
        "hinglish": "Mera voice module available nahi hai, isliye jawab text mein de raha hoon.",
    },
    "look_at_screen": {
        "en": "I've put the details on screen, sir.",
        "hi": "सर, विवरण स्क्रीन पर लिख दिया है।",
        "hinglish": "Sir, details screen par likh di hain.",
    },
    "idle_hint": {
        "en": 'say "Hey Jarvis" or press Ctrl+Alt+J',
        "hi": '"Hey Jarvis" boliye ya Ctrl+Alt+J dabaiye',
        "hinglish": '"Hey Jarvis" boliye ya Ctrl+Alt+J dabaiye',
    },
}


def _tod(lang: str) -> str:
    h = datetime.now().hour
    if lang == "en":
        return "morning" if 5 <= h < 12 else "afternoon" if h < 17 else "evening"
    # Hindi / Hinglish
    if 5 <= h < 12:
        return "subah"
    if 12 <= h < 16:
        return "dopahar"
    if 16 <= h < 20:
        return "shaam"
    return "raat"


def phrase(key: str, lang: str = "en", **fmt: Any) -> str:
    lang = lang if lang in ("en", "hi", "hinglish") else "en"
    entry = _PHRASES.get(key) or {}
    text = entry.get(lang) or entry.get("en") or key
    if "{tod" in text:
        tod = _tod(lang)
        text = text.replace("{tod_hi}", tod).replace("{tod}", tod)
    if fmt:
        try:
            text = text.format(**fmt)
        except Exception:
            pass
    return text


def greeting(lang: str = "en") -> str:
    return phrase("greeting", lang)


def localize(text: str, lang: Optional[str], brain=None, max_new_tokens: int = 400) -> str:
    """Translate a dynamic reply into Hindi/Hinglish when needed.

    With a local LLM the translation is natural; without one we return the
    text unchanged (skill messages stay in English).
    """
    if not text or lang in (None, "", "en"):
        return text
    if lang not in ("hi", "hinglish"):
        return text
    if brain is None or not getattr(brain, "available", False):
        return text
    try:
        out = brain.chat(
            [{"role": "user", "content": (
                f"Translate the following assistant reply into {LANG_NAME[lang]}. Keep the polite, calm JARVIS butler tone, "
                f"keep names, paths, numbers and technical terms unchanged, and return ONLY the translation:\n\n{text}"
            )}],
            max_new_tokens=min(max_new_tokens, max(64, int(len(text) * 1.8))),
            temperature=0.2,
        )
        out = (out or "").strip().strip('"')
        if out and len(out) >= 0.4 * len(text):
            return out
    except Exception:
        pass
    return text
