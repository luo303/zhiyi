import re

from psycopg.types.json import Jsonb

CARD = ["问题", "答案", "来源"]
QUIZ = ["题目", "A", "B", "C", "正解", "解析", "来源"]


def parse_study(answer: str, citations: list[dict]) -> list[dict]:
    rows = [[x.strip() for x in line.strip().strip("|").split("|")]
            for line in answer.strip().splitlines() if line.strip()]
    if not 3 <= len(rows) <= 12 or rows[0] not in (CARD, QUIZ):
        return []
    header, divider, *body = rows
    if len(divider) != len(header) or not all(re.fullmatch(":?-+:?", x) for x in divider):
        return []
    sources = {c["index"]: c for c in citations}
    items = []
    for row in body:
        if len(row) != len(header) or not all(row):
            return []
        match = re.fullmatch(r"[\[【](\d{1,3})[\]】]", row[-1])
        if not match or not (source := sources.get(int(match[1]))):
            return []
        if source.get("kind") == "visual_uncertain":
            return []
        options, correct = [], None
        if header == QUIZ:
            options = row[1:4]
            if len(set(options)) != 3 or row[4] not in ("A", "B", "C"):
                return []
            correct = "ABC".index(row[4])
        items.append(dict(question=row[0], answer=row[-2], options=options,
                          correct=correct, source=source))
    return items


def save_study(conn, message_id, answer, citations):
    items = parse_study(answer, citations)
    for item in items:
        row = conn.execute(
            """INSERT INTO study_items(message_id, chunk_id, question, answer, options, correct)
               SELECT %s, id, %s, %s, %s, %s FROM chunks WHERE id=%s
               RETURNING id""",
            (message_id, item["question"], item["answer"], Jsonb(item["options"]),
             item["correct"], item["source"]["chunk_id"]),
        ).fetchone()
        if row:
            item.update(id=row["id"], mastered=None)
    return [item for item in items if "id" in item]


def load_study(conn, course_id: int, conversation_id: int | None = None):
    # History keeps its original version. Course practice follows the current version.
    scope = "cv.id=%s" if conversation_id is not None else "d.is_current"
    params = (course_id, conversation_id) if conversation_id is not None else (course_id,)
    return conn.execute(
        f"""SELECT i.id, i.question, i.answer, i.options, i.correct, i.mastered, i.message_id,
                   src AS source
            FROM study_items i JOIN messages m ON i.message_id=m.id
            JOIN conversations cv ON cv.id=m.conversation_id
            JOIN chunks ch ON ch.id=i.chunk_id
            JOIN documents d ON d.id=ch.document_id AND d.course_id=cv.course_id
            CROSS JOIN LATERAL jsonb_array_elements(m.citations) src
            WHERE cv.course_id=%s AND {scope} AND NOT d.deleting
              AND (src->>'chunk_id')::bigint=i.chunk_id
            ORDER BY i.message_id DESC, i.id""", params,
    ).fetchall()
