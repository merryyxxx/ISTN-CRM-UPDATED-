"""Canonical course names and the fuzzy mapping used by the spreadsheet importer."""
import re

UNSPECIFIED = "Unspecified (needs review)"
DM_AI = "Digital Marketing with AI"
DM_15 = "Digital Marketing (15 days)"
GRAPHIC = "Graphic Design"
DM_GRAPHIC = "Digital Marketing + Graphic Design"
N8N = "n8n Automation"
DS_15 = "Data Science (1.5 months)"
DS_3 = "Data Science (3 months)"
AIML = "AI/ML with Data Science using Python"
PYTHON = "Python Programming"
FLUTTER = "Flutter"
CYBER = "Cybersecurity with AI"
DATA_ANALYSIS = "Data Analysis"
AI_TOOLS = "AI Tools"

CANONICAL = [
    (DM_AI, "2 months"), (DM_15, "15 days"), (GRAPHIC, ""), (DM_GRAPHIC, ""), (N8N, ""),
    (DS_15, "1.5 months"), (DS_3, "3 months"), (AIML, ""), (PYTHON, ""), (FLUTTER, ""),
    (CYBER, ""), (DATA_ANALYSIS, ""), (AI_TOOLS, ""),
]


def map_course(text, fee=None):
    t = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not t:
        return UNSPECIFIED
    digital = re.search(r"digi|market|marek|markei", t)
    graphic = "graphic" in t
    if digital and graphic:
        return DM_GRAPHIC
    if digital:
        return DM_15 if re.search(r"\b15\b|fifteen", t) else DM_AI
    if graphic:
        return GRAPHIC
    if "n8n" in t or "automation" in t:
        return N8N
    if re.search(r"ai/ml|aiml|ai ml", t):
        return AIML
    if "data science" in t or re.fullmatch(r"1\.5 months?", t):
        if "1.5" in t:
            return DS_15
        if re.search(r"\b3\b|three", t):
            return DS_3
        return DS_15 if (fee is not None and 0 < fee < 8000) else DS_3
    if "python" in t:
        return PYTHON
    if "flutter" in t:
        return FLUTTER
    if re.search(r"cyber|secuirty|security", t):
        return CYBER
    if "data analysis" in t or "analytics" in t:
        return DATA_ANALYSIS
    if "ai tool" in t:
        return AI_TOOLS
    return re.sub(r"\s+", " ", text.strip()).title()[:120]


EXPENSE_RULES = [
    (r"salary", "SALARY"),
    (r"\brent\b", "RENT"),
    (r"refund", "REFUND"),
    (r"teacher", "INSTRUCTOR"),
    (r"food|khaja|coffee|sugar|fruit|grocer|chau ?chau|lunch|snack|\bjam\b|\btea\b|water", "FOOD"),
    (r"wifi|wi-fi|internet|data ?pack", "INTERNET"),
    (r"dollar|top ?up|gemini|canva|ai video|subscription|host", "SOFTWARE"),
    (r"boost|video|vids?\b|visit|banner|masterclass|event|poster", "MARKETING"),
    (r"\bmike\b|\bmic\b|\bfans?\b|chair|cable|iot|\bkeys?\b|laptop|monitor", "EQUIPMENT"),
]


def map_expense(remark):
    t = (remark or "").lower()
    for pattern, cat in EXPENSE_RULES:
        if re.search(pattern, t):
            return cat
    return "OTHER"
