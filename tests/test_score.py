"""
Unit tests for the Score Lambda — priority scoring engine.
Run with: pytest tests/ -v
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../src/lambdas/score"))

from handler import score_event, priority_label, build_opportunity_card, why_it_matters

from datetime import date, timedelta


def make_event(**overrides):
    base = {
        "event_id": "abc123",
        "event_name": "Test Event",
        "city": "Edison",
        "state": "NJ",
        "community": "Tamil",
        "event_type": "Pongal festival",
        "event_date": (date.today() + timedelta(days=45)).isoformat(),
        "estimated_footfall": 500,
        "vendor_allowed": True,
        "organizer": "Test Org",
        "source_url": "",
        "confidence": 0.9,
        "notes": "",
    }
    base.update(overrides)
    return base


class TestScoreEvent:
    def test_high_score_tamil_vendor_good_lead_time(self):
        evt = make_event(
            community="Tamil",
            vendor_allowed=True,
            event_date=(date.today() + timedelta(days=45)).isoformat(),
            confidence=0.9,
        )
        score, breakdown = score_event(evt)
        assert score >= 70, f"Expected High score, got {score}"
        assert breakdown["community_fit"] == 30
        assert breakdown["vendor_access"] == 20
        assert breakdown["lead_time"] == 40

    def test_medium_score_south_asian_no_vendor(self):
        evt = make_event(
            community="South Asian",
            vendor_allowed=False,
            event_date=(date.today() + timedelta(days=20)).isoformat(),
            confidence=0.7,
        )
        score, breakdown = score_event(evt)
        assert 40 <= score < 70, f"Expected Medium score, got {score}"
        assert breakdown["vendor_access"] == 0

    def test_low_score_unknown_community_too_close(self):
        evt = make_event(
            community="Unknown",
            vendor_allowed=False,
            event_date=(date.today() + timedelta(days=3)).isoformat(),
            confidence=0.4,
        )
        score, breakdown = score_event(evt)
        assert score < 40, f"Expected Low score, got {score}"
        assert breakdown["lead_time"] == 0

    def test_tamil_diaspora_scores_high_community_fit(self):
        evt = make_event(community="Tamil Diaspora")
        score, breakdown = score_event(evt)
        assert breakdown["community_fit"] == 30

    def test_desi_scores_high_community_fit(self):
        evt = make_event(community="Desi")
        score, breakdown = score_event(evt)
        assert breakdown["community_fit"] == 30

    def test_sri_lankan_scores_medium_community_fit(self):
        evt = make_event(community="Sri Lankan")
        score, breakdown = score_event(evt)
        assert breakdown["community_fit"] == 15

    def test_confidence_contributes_to_score(self):
        low_conf  = make_event(confidence=0.1)
        high_conf = make_event(confidence=1.0)
        low_score,  low_b  = score_event(low_conf)
        high_score, high_b = score_event(high_conf)
        assert high_b["confidence"] > low_b["confidence"]

    def test_invalid_date_does_not_crash(self):
        evt = make_event(event_date="not-a-date")
        score, breakdown = score_event(evt)
        assert breakdown["lead_time"] == 0

    def test_missing_date_does_not_crash(self):
        evt = make_event()
        del evt["event_date"]
        score, breakdown = score_event(evt)
        assert breakdown["lead_time"] == 0


class TestPriorityLabel:
    def test_high_at_70(self):
        assert priority_label(70) == "High"

    def test_high_at_100(self):
        assert priority_label(100) == "High"

    def test_medium_at_40(self):
        assert priority_label(40) == "Medium"

    def test_medium_at_69(self):
        assert priority_label(69) == "Medium"

    def test_low_at_39(self):
        assert priority_label(39) == "Low"

    def test_low_at_0(self):
        assert priority_label(0) == "Low"


class TestBuildOpportunityCard:
    def test_card_has_required_fields(self):
        evt = make_event()
        card = build_opportunity_card(evt)
        required = [
            "event_id", "event_name", "city", "community",
            "event_date", "priority", "why_it_matters",
            "recommended_next_action", "scored_at",
        ]
        for field in required:
            assert field in card, f"Missing field: {field}"

    def test_internal_fields_present(self):
        evt = make_event()
        card = build_opportunity_card(evt)
        assert "_score" in card
        assert "_breakdown" in card

    def test_high_priority_card_has_action_verb(self):
        evt = make_event(
            community="Tamil",
            vendor_allowed=True,
            event_date=(date.today() + timedelta(days=45)).isoformat(),
        )
        card = build_opportunity_card(evt)
        assert card["priority"] == "High"
        assert "Contact" in card["recommended_next_action"]
