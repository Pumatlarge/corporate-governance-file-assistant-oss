from app.validation import validate_meeting


def test_vote_total_must_match_attendance():
    meeting = {
        "board_term": "第一届",
        "meeting_number": "第一次",
        "mode": "书面传签方式",
        "attendance": [
            {"person_id": 1, "status": "onsite"},
            {"person_id": 2, "status": "onsite"},
        ],
        "proposals": [
            {
                "title": "测试议案",
                "body_json": {"type": "doc"},
                "vote": {"agree": 1, "oppose": 0, "abstain": 0, "recuse": 0},
                "recused_person_ids": [],
            }
        ],
    }
    result = validate_meeting(meeting)
    assert not result["valid"]
    assert "实际参与表决人数" in result["errors"][0]

