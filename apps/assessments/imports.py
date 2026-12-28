import csv
import re
from io import BytesIO, StringIO


SUPPORTED_EXTENSIONS = {".csv", ".xlsx", ".docx", ".pdf"}
TYPE_ALIASES = {
    "mc": "mc", "multiple choice": "mc", "multiple-choice": "mc",
    "tf": "tf", "true false": "tf", "true/false": "tf",
    "mt": "mt", "matching": "mt", "matching type": "mt",
    "id": "id", "identification": "id",
    "sa": "sa", "short answer": "sa",
    "numeric": "numeric", "number": "numeric",
    "essay": "es", "es": "es",
    "position paper": "pp", "pp": "pp",
    "case study": "cs", "cs": "cs",
    "narrative report": "nr", "nr": "nr",
    "performance task": "pt", "performance-based task": "pt", "pt": "pt",
}


def _normal_key(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


def _points(value, default=1):
    try:
        points = int(float(str(value).strip()))
        return min(max(points, 1), 100)
    except (TypeError, ValueError):
        return default


def _question_type(value):
    return TYPE_ALIASES.get(_normal_key(value).replace("_", " "))


def _convert_row(row, index):
    text = str(row.get("question") or row.get("text") or "").strip()
    if not text:
        return None, "Question text is required"

    raw_type = row.get("type") or row.get("question_type") or "mc"
    qtype = _question_type(raw_type)
    if not qtype:
        return None, "Unsupported question type: {}".format(raw_type)

    points = _points(row.get("points") or row.get("point"), 1)
    item = {
        "text": text,
        "type": qtype,
        "mode": "subjective" if qtype in {"es", "pp", "cs", "nr", "pt"} else "auto",
        "points": points,
    }

    if qtype == "mc":
        choices = []
        for key in ("a", "b", "c", "d", "e", "f"):
            choice = str(row.get("choice_{}".format(key)) or row.get(key) or "").strip()
            if choice:
                choices.append(choice)
        if not choices:
            raw_choices = str(row.get("choices") or "").strip()
            choices = [part.strip() for part in re.split(r"\s*[|;]\s*", raw_choices) if part.strip()]
        if len(choices) < 2:
            return None, "Multiple choice needs at least two choices"
        correct = str(row.get("correct_answer") or row.get("answer") or "").strip()
        if not correct:
            return None, "Multiple choice needs a correct answer"
        correct_index = None
        if correct.upper() in list("ABCDEF"):
            letter_index = ord(correct.upper()) - ord("A")
            if letter_index < len(choices):
                correct_index = letter_index
        if correct_index is None:
            for choice_index, choice in enumerate(choices):
                if correct.casefold() == choice.casefold():
                    correct_index = choice_index
                    break
        if correct_index is None:
            return None, "Correct answer does not match a choice"
        item["options"] = choices
        item["correct"] = correct_index
        item["optImgs"] = {}
    elif qtype == "tf":
        answer = str(row.get("correct_answer") or row.get("answer") or "").strip().casefold()
        if answer in {"true", "t", "1", "yes"}:
            item["tf"] = True
        elif answer in {"false", "f", "0", "no"}:
            item["tf"] = False
        else:
            return None, "True/false answer must be True or False"
    elif qtype == "mt":
        raw_matches = row.get("matches") or row.get("matching_pairs") or row.get("answer") or ""
        item["match"] = str(raw_matches).replace("|", "\n").replace(";", "\n").strip()
        if not item["match"]:
            return None, "Matching type needs Left = Right pairs"
    elif qtype == "numeric":
        answer = str(row.get("correct_answer") or row.get("answer") or "").strip()
        tolerance = str(row.get("tolerance") or "0").strip()
        try:
            float(answer)
            float(tolerance)
        except ValueError:
            return None, "Numeric answer and tolerance must be numbers"
        item["answer"] = answer
        item["tolerance"] = tolerance
    elif qtype in {"id", "sa"}:
        answer = str(row.get("correct_answer") or row.get("answer") or row.get("accepted_answers") or "").strip()
        if not answer:
            return None, "Identification/short answer needs an accepted answer"
        if qtype == "id":
            item["idAns"] = answer
        else:
            item["saAns"] = answer
    else:
        item["rubric"] = str(row.get("rubric") or "").strip()
    return item, None


def _table_rows(headers, values):
    normal_headers = [_normal_key(header) for header in headers]
    return [
        {normal_headers[index]: str(value).strip() if value is not None else ""}
        for index, value in enumerate(values)
        if index < len(normal_headers)
    ]


def parse_tabular(filename, content):
    ext = "." + str(filename or "").rsplit(".", 1)[-1].lower()
    raw_rows = []
    if ext == ".csv":
        text = content.decode("utf-8-sig", errors="replace")
        for row in csv.DictReader(StringIO(text)):
            raw_rows.append({_normal_key(key): (value or "").strip() for key, value in row.items() if key is not None})
    elif ext == ".xlsx":
        try:
            import openpyxl
        except ImportError as exc:
            raise ValueError("Excel import requires openpyxl.") from exc
        workbook = openpyxl.load_workbook(BytesIO(content), read_only=True, data_only=True)
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            return []
        headers = [_normal_key(value) for value in rows[0]]
        for values in rows[1:]:
            row = {}
            for index, value in enumerate(values):
                if index < len(headers) and headers[index]:
                    row[headers[index]] = "" if value is None else str(value).strip()
            if any(row.values()):
                raw_rows.append(row)
    return raw_rows


def parse_docx(content):
    try:
        from docx import Document
    except ImportError as exc:
        raise ValueError("Word import requires python-docx.") from exc

    document = Document(BytesIO(content))
    lines = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for table_row in table.rows:
            lines.append(" | ".join(cell.text.strip().replace("\n", " ") for cell in table_row.cells))
    return lines


def parse_pdf(content):
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError("PDF import requires pypdf.") from exc
    reader = PdfReader(BytesIO(content))
    lines = []
    for page in reader.pages:
        text = page.extract_text() or ""
        lines.extend(line.strip() for line in text.splitlines() if line.strip())
    return lines


def parse_structured_lines(lines):
    questions = []
    errors = []
    current = None
    answer_pattern = re.compile(r"^(?:answer|correct(?: answer)?|key)\s*[:=-]?\s*(.*)$", re.I)

    for raw_line in lines:
        line = str(raw_line).strip()
        if not line:
            continue
        match = re.match(r"^(?:question\s*)?(\d+)[.):-]\s*(.+)$", line, re.I)
        if match:
            if current:
                item, error = _convert_row(current, len(questions) + 1)
                if item:
                    questions.append(item)
                elif error:
                    errors.append("Question {}: {}".format(len(questions) + 1, error))
            current = {"question": match.group(2).strip(), "type": "mc", "points": "1"}
            continue
        if current is None:
            continue
        choice_match = re.match(r"^([A-F])[.)-]\s*(.+)$", line, re.I)
        if choice_match:
            current["choice_" + choice_match.group(1).lower()] = choice_match.group(2).strip()
            continue
        answer_match = answer_pattern.match(line)
        if answer_match:
            current["answer"] = answer_match.group(1).strip()
            continue
        type_match = re.match(r"^type\s*[:=-]\s*(.+)$", line, re.I)
        if type_match:
            current["type"] = type_match.group(1).strip()
            continue
        points_match = re.match(r"^points?\s*[:=-]\s*(\d+)$", line, re.I)
        if points_match:
            current["points"] = points_match.group(1)
            continue
        current["question"] += "\n" + line

    if current:
        item, error = _convert_row(current, len(questions) + 1)
        if item:
            questions.append(item)
        elif error:
            errors.append("Question {}: {}".format(len(questions) + 1, error))
    return questions, errors


def parse_assessment_file(filename, content):
    ext = "." + str(filename or "").rsplit(".", 1)[-1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError("Use CSV, XLSX, DOCX, or PDF.")
    if len(content) > 10 * 1024 * 1024:
        raise ValueError("The import file must not exceed 10 MB.")

    if ext in {".csv", ".xlsx"}:
        rows = parse_tabular(filename, content)
        questions = []
        errors = []
        for index, row in enumerate(rows, start=1):
            item, error = _convert_row(row, index)
            if item:
                questions.append(item)
            elif error:
                errors.append("Row {}: {}".format(index + 1, error))
        return questions, errors

    lines = parse_docx(content) if ext == ".docx" else parse_pdf(content)
    return parse_structured_lines(lines)
