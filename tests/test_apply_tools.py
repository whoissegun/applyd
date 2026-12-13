from __future__ import annotations

import json
import os
import unittest
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from applyd.apply.tools import (
    _SNAPSHOT_JS,
    TOOL_DEFS,
    _date_profile_guard,
    _grounded_fill_value,
    _historical_production_claim,
    click_many,
    fill_autocomplete,
    inspect_dropdowns,
    open_dropdown,
    pick_option,
    _profile_click_guard,
    _resume_upload_guard,
    _select_profile_guard,
    _match_option,
    _field_specific_option_value,
    _solve_brightdata_captcha,
    click,
    dispatch,
    select_option,
    snapshot,
    submit,
)
from applyd.apply.runner import (
    _empty_zero_usage_completion,
    _max_turns_verdict,
    _missing_info_labels,
    _sanitize_tool_args,
    _sanitize_tool_result,
    _tool_signature,
    _normalize_report_status,
    _profile_already_answers,
    _terminal_tool_verdict,
    run_apply,
)
from applyd.discovery.routing import preferred_apply_url


class _Locator:
    def __init__(self, control):
        self.control = control

    def evaluate(self, *_args, **_kwargs):
        return self.control


class _Page:
    def __init__(self, control):
        self.control = control

    def locator(self, _selector):
        return self

    @property
    def first(self):
        return _Locator(self.control)


class _WaitPage:
    def wait_for_timeout(self, _milliseconds):
        return None


class ApplyToolBindingTests(unittest.TestCase):
    def test_empty_zero_usage_completion_is_distinct_from_agent_prose(self) -> None:
        empty_message = SimpleNamespace(content=None, tool_calls=[])
        empty = SimpleNamespace(
            usage=None,
            choices=[SimpleNamespace(message=empty_message, finish_reason="stop")],
        )
        prose = SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=3, cost=0.001),
            choices=[SimpleNamespace(
                message=SimpleNamespace(content="I cannot continue", tool_calls=[]),
                finish_reason="stop",
            )],
        )
        self.assertTrue(_empty_zero_usage_completion(empty))
        self.assertFalse(_empty_zero_usage_completion(prose))

    def test_runner_retries_empty_zero_usage_forced_tool_completion(self) -> None:
        def response(*calls):
            tool_calls = [
                SimpleNamespace(
                    id=f"call-{index}",
                    function=SimpleNamespace(
                        name=name, arguments=json.dumps(arguments)
                    ),
                )
                for index, (name, arguments) in enumerate(calls)
            ]
            message = MagicMock()
            message.tool_calls = tool_calls
            message.content = None
            message.model_dump.return_value = {"role": "assistant"}
            return SimpleNamespace(
                usage=SimpleNamespace(cost=0),
                choices=[SimpleNamespace(
                    message=message, finish_reason="tool_calls"
                )],
            )

        empty_message = MagicMock()
        empty_message.tool_calls = []
        empty_message.content = None
        empty_message.model_dump.return_value = {"role": "assistant"}
        empty = SimpleNamespace(
            id="empty-response",
            usage=None,
            choices=[SimpleNamespace(
                message=empty_message, finish_reason="stop"
            )],
        )
        client = MagicMock()
        client.chat.completions.create.side_effect = [
            empty,
            response(("navigate", {})),
            response(("snapshot", {})),
            response(("report_done", {
                "status": "review", "note": "review:manual_artifact"
            })),
        ]

        @contextmanager
        def fake_browser(*_args, **_kwargs):
            yield MagicMock()

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake"}), patch(
            "applyd.apply.runner._make_client", return_value=client
        ), patch(
            "applyd.apply.runner.browser_page", fake_browser
        ), patch(
            "applyd.apply.runner.dispatch",
            side_effect=["ok: loaded", "GATE DETECTED: MANUAL ARTIFACT"],
        ) as dispatch_mock, patch(
            "applyd.apply.runner._start_hard_watchdog"
        ) as watchdog, patch(
            "applyd.apply.runner.load_env"
        ), patch(
            "applyd.apply.runner.build_code_reader", return_value=None
        ), patch(
            "applyd.apply.runner.time.sleep"
        ):
            watchdog.return_value.set.return_value = None
            result = run_apply(
                job_id="job-empty-retry", company="Example", title="Engineer",
                job_url="https://example.test/job", resume_pdf_path="resume.pdf",
                profile_md="{}", test_mode=False,
            )

        self.assertEqual(result["status"], "review")
        self.assertEqual(client.chat.completions.create.call_count, 4)
        self.assertEqual(dispatch_mock.call_count, 2)
        provider = client.chat.completions.create.call_args_list[0].kwargs[
            "extra_body"
        ]["provider"]
        self.assertIn("digitalocean", provider["ignore"])
        self.assertTrue(provider["allow_fallbacks"])
        self.assertTrue(provider["require_parameters"])

    def test_final_turn_confirmation_enters_review_not_failed(self) -> None:
        status, note = _max_turns_verdict(24, 25)
        self.assertEqual(status, "review")
        self.assertIn("submission_confirmation_unacknowledged", note)
        self.assertEqual(
            _max_turns_verdict(None, 25),
            ("failed", "hit MAX_TURNS=25 without report_done"),
        )

    def test_missing_info_labels_are_extracted_for_profile_guard(self) -> None:
        self.assertEqual(
            _missing_info_labels("review:missing_info | field='GPA'"),
            ["GPA"],
        )
        self.assertEqual(
            _missing_info_labels(
                "review:missing_info | fields=Country of residence; Which state are you located in?"
            ),
            ["Country of residence", "Which state are you located in?"],
        )

    def test_trace_redacts_typed_values_and_snapshot_values(self) -> None:
        args = _sanitize_tool_args(
            "fill_many",
            {"fields": [{"ref": "r1", "value": "private@example.com"}]},
        )
        self.assertEqual(args, {"fields": [{"ref": "r1", "value_chars": 19}]})
        result = _sanitize_tool_result(
            "r1: [input/text *] 'Email' value='private@example.com'"
        )
        self.assertNotIn("private@example.com", result)
        self.assertIn("value='<redacted>'", result)

    def test_repeated_action_signature_is_order_independent(self) -> None:
        self.assertEqual(
            _tool_signature("fill", {"ref": "r1", "value": "x"}),
            _tool_signature("fill", {"value": "x", "ref": "r1"}),
        )

    def test_human_solvable_gates_normalize_to_review(self) -> None:
        self.assertEqual(
            _normalize_report_status("failed", "gated:captcha — timeout"),
            "review",
        )
        self.assertEqual(
            _normalize_report_status("skipped", "gated:email_verification"),
            "review",
        )

    def test_captcha_tool_failure_ends_without_another_model_turn(self) -> None:
        self.assertEqual(
            _terminal_tool_verdict(
                "submit", "error: captcha did not resolve within 90s"
            ),
            ("review", "gated:captcha"),
        )
        self.assertIsNone(_terminal_tool_verdict("fill", "error: timeout"))

    def test_greenhouse_apply_uses_embedded_form(self) -> None:
        url = preferred_apply_url(
            "simplifyjobs:anything",
            "https://boards.greenhouse.io/geotab/jobs/1234567",
            company="Geotab",
        )
        self.assertIn("job-boards.greenhouse.io/embed/job_app", url)
        self.assertIn("token=1234567", url)

    def test_report_done_supports_review_queue(self) -> None:
        report = next(
            item for item in TOOL_DEFS if item["function"]["name"] == "report_done"
        )
        statuses = report["function"]["parameters"]["properties"]["status"]["enum"]
        self.assertIn("review", statuses)

    def test_cover_letter_upload_tool_is_available(self) -> None:
        names = {item["function"]["name"] for item in TOOL_DEFS}
        self.assertIn("upload_cover_letter", names)

    def test_one_call_dropdown_tool_is_available(self) -> None:
        names = {item["function"]["name"] for item in TOOL_DEFS}
        self.assertIn("select_option", names)
        self.assertIn("inspect_dropdowns", names)

    def test_required_question_preflight_tool_is_available(self) -> None:
        names = {item["function"]["name"] for item in TOOL_DEFS}
        self.assertIn("preflight", names)

    def test_structured_profile_overrides_false_work_authorization_gap(self) -> None:
        profile = {
            "work_authorization": {
                "US": {"authorized": False, "requires_sponsorship": True}
            }
        }
        self.assertTrue(_profile_already_answers(
            "Are you legally authorized to work in the US?", profile
        ))
        self.assertTrue(_profile_already_answers(
            "Will you require immigration sponsorship, for example H-1B status?", profile
        ))
        self.assertFalse(_profile_already_answers(
            "Have you ever held a U.S. security clearance?", profile
        ))
        self.assertTrue(_profile_already_answers(
            "Will you now or in the future require sponsorship?",
            profile,
            job_locations=["Boston, MA"],
        ))
        self.assertTrue(_profile_already_answers(
            "Do you require employer sponsorship to work in the United States?",
            profile,
        ))
        self.assertTrue(_profile_already_answers(
            "Do you currently have the legal right to work in one of these locations?",
            profile,
            job_locations=["Toronto, Canada", "New York, NY"],
        ))

    def test_structured_profile_overrides_false_city_gap(self) -> None:
        self.assertTrue(_profile_already_answers(
            "Location (City)*", {"address_city": "Ottawa"}
        ))
        self.assertTrue(_profile_already_answers(
            "Current location", {
                "address_city": "Ottawa",
                "address_region": "Ontario",
                "address_country": "Canada",
            },
        ))

    def test_structured_profile_overrides_street_and_current_company_gaps(self) -> None:
        profile = {
            "address_line1": "123 Main Street",
            "current_company": "Carleton University (student)",
        }
        self.assertTrue(_profile_already_answers("Street Address:*", profile))
        self.assertTrue(_profile_already_answers("Current company", profile))

    def test_profile_answers_graduation_date_and_remote_city_question(self) -> None:
        profile = {
            "expected_grad_date": "2027-04",
            "address_city": "Ottawa",
            "address_region": "Ontario",
            "address_country": "Canada",
        }
        self.assertTrue(_profile_already_answers("What is your graduation date?", profile))
        self.assertTrue(_profile_already_answers(
            "Are you located in the greater Seattle area?", profile
        ))

    def test_preferred_first_name_uses_profile_first_name(self) -> None:
        self.assertTrue(_profile_already_answers(
            "Preferred First Name*", {"first_name": "Jane"}
        ))

    def test_linkedin_profile_is_not_a_missing_fact(self) -> None:
        self.assertTrue(_profile_already_answers('LinkedIn Profile*',
            {'linkedin_url':'https://www.linkedin.com/in/example'}))
        self.assertFalse(_profile_already_answers('LinkedIn Profile*', {}))

    def test_role_country_is_known_but_native_language_is_not_inferred(self):
        self.assertTrue(_profile_already_answers(
            'Base Location: Are you currenlty based in the same country this role is in?',
            {'address_country':'Canada'}, job_locations=['London, UK']))
        self.assertFalse(_profile_already_answers('What is your native language?',
            {'spoken_languages':['English','French']}))

    def test_full_name_gap_uses_grounded_profile_name(self) -> None:
        self.assertTrue(_profile_already_answers(
            "Full name", {"first_name": "Jane", "last_name": "Doe"}
        ))
        self.assertFalse(_profile_already_answers(
            "Full name", {"first_name": "Jane"}
        ))

    def test_education_labels_use_structured_profile(self) -> None:
        profile = {
            "school": "Carleton University",
            "degree": "Bachelor of Computer Science",
            "major": "Computer Science",
        }
        self.assertTrue(_profile_already_answers("Education", profile))
        self.assertTrue(_profile_already_answers("Degree", profile))
        self.assertTrue(_profile_already_answers("Discipline*", profile))

    def test_school_name_does_not_ground_high_school_performance(self) -> None:
        profile = {"school": "Carleton University"}
        self.assertFalse(_profile_already_answers(
            "How did you perform in mathematics at high school?*", profile
        ))
        self.assertFalse(_profile_already_answers(
            "Please provide evidence for the high school performance above", profile
        ))

        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "How did you perform in mathematics at high school?*",
            "data-applyd-label": "How did you perform in mathematics at high school?*",
        }.get(name)
        self.assertIn(
            "academic performance is not in the structured profile",
            _select_profile_guard(
                page, "r20", "Top 10% at school", profile, "", []
            ) or "",
        )

        fill_page = MagicMock()
        fill_locator = MagicMock()
        fill_page.locator.return_value.first = fill_locator
        fill_locator.evaluate.return_value = (
            "Please provide evidence for the high school performance above"
        )
        with self.assertRaisesRegex(ValueError, "academic performance"):
            _grounded_fill_value(fill_page, "r24", "invented ranking", profile)

    def test_motivation_and_hourly_rate_are_not_false_profile_gaps(self) -> None:
        self.assertTrue(_profile_already_answers(
            "Why do you want to join LiveFlow?", {}
        ))
        self.assertTrue(_profile_already_answers(
            "What is your expected hourly rate?*",
            {"salary_expectation": {
                "strategy": "use_posted_range_or_negotiable",
                "fallback": "Negotiable",
            }},
        ))
        self.assertFalse(_profile_already_answers(
            "Upload a video explaining why you want to join us", {}
        ))
        self.assertTrue(_profile_already_answers(
            "Which languages do you speak?",
            {"spoken_languages": ["English"]},
        ))
        self.assertFalse(_profile_already_answers(
            "How would you rate your conversational English fluency?",
            {"spoken_languages": ["English"], "language_proficiency": None},
        ))
        self.assertTrue(_profile_already_answers(
            "How would you rate your conversational English fluency?",
            {
                "spoken_languages": ["English"],
                "language_proficiency": {"English": "Advanced (B2)"},
            },
        ))

    @patch("applyd.apply.tools._ref_locator")
    def test_raw_language_pick_cannot_invent_bilingual_proficiency(
        self, ref_locator
    ) -> None:
        question = "How would you rate your conversational English fluency?"
        option_locator = MagicMock()
        option_locator.evaluate.return_value = "div"
        option_locator.inner_text.return_value = "Bilingual (C1-C2)"
        target_locator = MagicMock()
        target_locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        ref_locator.side_effect = lambda _page, ref: (
            option_locator if ref == "o1" else target_locator
        )
        page = MagicMock()
        page.evaluate.return_value = {"ref": "r31", "label": question}
        profile = {
            "spoken_languages": ["English"],
            "language_proficiency": None,
        }

        result = pick_option(page, "o1", profile)

        self.assertIn("language proficiency is not in the structured profile", result)
        option_locator.click.assert_not_called()

    def test_newsbreak_production_history_requires_exact_attestation(self) -> None:
        questions = (
            "Have you built and deployed a production system using LLMs?",
            "Have you built any system that automatically optimizes decisions based on feedback signals?",
            "Have you worked on advertising systems, recommendation systems, or ranking/optimization systems in production?",
            "Have you built production backend services (not prototypes) involving APIs?",
            "Have you shipped ML/AI models or systems that were used in real production traffic?",
            "Have you worked on systems that directly impacted business metrics such as revenue, conversion rate, or advertiser spend?",
        )
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        profile = {"spoken_languages": ["English"]}
        for question in questions:
            with self.subTest(question=question):
                locator.get_attribute.side_effect = lambda name: {
                    "data-applyd-question": question,
                    "data-applyd-label": question,
                }.get(name)
                self.assertTrue(_historical_production_claim(question))
                self.assertFalse(_profile_already_answers(question, profile))
                for answer in ("Yes", "No"):
                    self.assertIn(
                        "production/business-history claim is not explicitly attested",
                        _select_profile_guard(
                            page, "r27", answer, profile, "Shipped recommendations", []
                        ) or "",
                    )

        profile["historical_application_answers"] = {questions[0]: True}
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": questions[0],
            "data-applyd-label": questions[0],
        }.get(name)
        self.assertTrue(_profile_already_answers(questions[0], profile))
        self.assertIsNone(_select_profile_guard(page, "r27", "Yes", profile, "", []))
        self.assertIn("refused contradictory", _select_profile_guard(
            page, "r27", "No", profile, "", []
        ) or "")

    def test_compensation_field_rejects_nan_placeholder(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "What are your salary expectations?"
        with self.assertRaisesRegex(ValueError, "invalid compensation placeholder"):
            _grounded_fill_value(
                page,
                "r15",
                "NaN",
                {"salary_expectation": {
                    "strategy": "use_posted_range_or_negotiable",
                    "fallback": "Negotiable",
                }},
            )

    def test_structured_profile_overrides_country_and_region_gaps(self) -> None:
        profile = {"address_country": "Canada", "address_region": "Ontario"}
        self.assertTrue(_profile_already_answers(
            "Country (field0 dropdown): current residence", profile
        ))
        self.assertTrue(_profile_already_answers(
            "Which state are you located in?", profile
        ))

    def test_location_specific_visa_question_uses_job_region(self) -> None:
        profile = {"work_authorization": {
            "UK": {"authorized": False, "requires_sponsorship": True}
        }}
        self.assertTrue(_profile_already_answers(
            "Would you now or in the future require a visa for employment "
            "for where this job is based?",
            profile,
            job_locations=["London, United Kingdom"],
        ))

    def test_resume_overrides_false_employment_history_gap(self) -> None:
        self.assertTrue(_profile_already_answers(
            "Who is your current or previous employer?*",
            {},
            resume_text="Lyft, Software Developer Intern",
        ))

    def test_false_location_premise_is_answerable(self) -> None:
        self.assertTrue(_profile_already_answers(
            "If located in the US, in what city and state do you reside?*",
            {"address_country": "Canada", "address_country_code": "CA"},
        ))
        self.assertTrue(_profile_already_answers(
            "This role requires residency in London, UK. Are you currently living in that area?",
            {"address_city": "Ottawa", "address_region": "Ontario",
             "address_country": "Canada"},
        ))

    def test_target_company_history_and_family_defaults_are_answerable(self) -> None:
        profile = {"background_defaults": {
            "never_employed_by_target_unless_listed_on_resume": True,
            "no_immediate_family_at_target_company": True,
        }}
        self.assertTrue(_profile_already_answers(
            "Have you ever been employed by SimpliSafe?",
            profile,
            company="SimpliSafe",
            resume_text="Lyft and Shopify",
        ))
        self.assertTrue(_profile_already_answers(
            "Does an immediate family member work at SimpliSafe?", profile
        ))

    def test_clearance_and_export_control_are_structured(self) -> None:
        profile = {
            "security_clearance": {
                "US": {"held": False, "past_level": "none", "eligible": False}
            },
            "export_control": {
                "us_person": False, "classification": "foreign_person"
            },
        }
        self.assertTrue(_profile_already_answers(
            "Are you eligible to obtain a U.S. security clearance?", profile
        ))
        self.assertTrue(_profile_already_answers(
            "What U.S. security clearance have you held in the past?", profile
        ))
        self.assertTrue(_profile_already_answers(
            "EXPORT CONTROLS - select your status", profile
        ))

    def test_available_now_date_is_runner_grounded(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "When can you start a new role?"
        value, note = _grounded_fill_value(
            page,
            "r12",
            "2025-06-01",
            {"earliest_start_date": "immediately"},
        )
        self.assertRegex(value, r"^\d{4}-\d{2}-\d{2}$")
        self.assertNotEqual(value, "2025-06-01")
        self.assertIn("grounded start date", note or "")

    def test_when_are_you_available_is_runner_grounded(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "When are you available to begin?"
        value, note = _grounded_fill_value(
            page, "r12", "Eventually", {"earliest_start_date": "now"}
        )
        self.assertRegex(value, r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("grounded start date", note or "")
        self.assertTrue(_profile_already_answers(
            "When are you available to begin?",
            {"earliest_start_date": "now"},
        ))

    def test_ambiguous_start_date_is_not_treated_as_availability(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "Start date year"
        value, note = _grounded_fill_value(
            page,
            "r12",
            "2022",
            {"earliest_start_date": "immediately"},
        )
        self.assertEqual(value, "2022")
        self.assertIsNone(note)

    def test_instabase_cohort_dates_cannot_replace_grounded_dates(self) -> None:
        profile = {
            "expected_grad_date": "2027-04",
            "earliest_start_date": "immediately",
        }
        self.assertIn("contradicts grounded graduation date", _date_profile_guard(
            "Graduation Date", "July 2026", profile,
            today=date(2026, 9, 10),
        ) or "")
        self.assertIsNone(_date_profile_guard(
            "Graduation Date", "April 2027", profile,
            today=date(2026, 9, 10),
        ))
        self.assertIn("before the current month", _date_profile_guard(
            "Target Start Date", "June 2026", profile,
            today=date(2026, 9, 10),
        ) or "")
        self.assertIsNone(_date_profile_guard(
            "Target Start Date", "October 2026", profile,
            today=date(2026, 9, 10),
        ))
        self.assertIn("contradicts grounded graduation date", _date_profile_guard(
            "Are you graduating Summer of 2027?", "Yes", profile,
            today=date(2026, 9, 10),
        ) or "")
        self.assertIsNone(_date_profile_guard(
            "Are you graduating Summer of 2027?", "No", profile,
            today=date(2026, 9, 10),
        ))

    def test_grounded_graduation_month_matches_ats_cohort_ranges(self) -> None:
        profile = {"expected_grad_date": "2027-04"}
        for option in (
            "Spring 2027",
            "January - June 2027",
            "April to July 2027",
        ):
            with self.subTest(option=option):
                self.assertIsNone(_date_profile_guard(
                    "Please confirm your graduation date:", option, profile,
                ))
        self.assertIn(
            "contradicts grounded graduation date",
            _date_profile_guard(
                "Please confirm your graduation date:",
                "May/June 2028",
                profile,
            ) or "",
        )

    def test_maven_boolean_start_date_uses_date_in_question(self) -> None:
        profile = {"earliest_start_date": "immediately"}
        label = "Are you available to start from Monday 6th September 2027?"
        self.assertIsNone(_date_profile_guard(
            label, "Yes", profile, today=date(2026, 9, 10),
        ))
        self.assertIn("contradicts grounded availability", _date_profile_guard(
            label, "No", profile, today=date(2026, 9, 10),
        ) or "")
        self.assertIn("contradicts grounded availability", _date_profile_guard(
            "Are you available to start 6th September 2025?",
            "Yes",
            profile,
            today=date(2026, 9, 10),
        ) or "")

    @patch("applyd.apply.tools._ref_locator")
    def test_raw_pick_option_cannot_bypass_date_guard(self, ref_locator) -> None:
        locator = MagicMock()
        locator.evaluate.return_value = "div"
        locator.inner_text.return_value = "July 2026"
        ref_locator.return_value = locator
        page = MagicMock()
        page.evaluate.return_value = "Graduation Date"
        result = pick_option(page, "o3", {
            "expected_grad_date": "2027-04",
        })
        self.assertIn("contradicts grounded graduation date", result)
        locator.click.assert_not_called()

    def test_name_pronunciation_cannot_be_invented(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "Name pronunciation"
        with self.assertRaisesRegex(ValueError, "not in the structured profile"):
            _grounded_fill_value(page, "r6", "invented phonetics", {
                "first_name": "Jane",
            })
        value, note = _grounded_fill_value(page, "r6", "wrong", {
            "name_pronunciation": "explicit pronunciation",
        })
        self.assertEqual(value, "explicit pronunciation")
        self.assertIn("grounded name pronunciation", note or "")

    def test_onsite_negative_option_is_blocked_when_profile_is_willing(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "Are you able to work from our NYC office 5 days per week?",
            "data-applyd-option": "No",
        }.get(name)
        result = _profile_click_guard(page, "r13", {
            "employment_preferences": {
                "willing_to_relocate": True,
                "willing_to_work_onsite": True,
            }
        })
        self.assertIn("refused contradictory option", result or "")

    def test_office_frequency_and_any_role_preflight_use_profile_preferences(self) -> None:
        profile = {"employment_preferences": {
            "willing_to_work_onsite": True,
            "willing_to_work_any_onsite_schedule": True,
            "accept_any_role_option": True,
        }}
        self.assertTrue(_profile_already_answers(
            "Are you happy to work from our office at least 3 days a week?",
            profile,
        ))
        self.assertTrue(_profile_already_answers(
            "What role are you applying for?",
            profile,
        ))

    def test_generic_optional_upload_gap_is_overridden_by_runner_resume(self) -> None:
        self.assertTrue(_profile_already_answers(
            "File upload areas", {}, resume_text="grounded resume latex"
        ))

    def test_exact_resume_gap_is_overridden_by_runner_resume(self) -> None:
        self.assertTrue(_profile_already_answers(
            "Resume", {}, resume_text="grounded resume latex"
        ))

    def test_structured_profile_overrides_false_relocation_gap(self) -> None:
        profile = {
            "employment_preferences": {"willing_to_relocate": True}
        }
        self.assertTrue(_profile_already_answers(
            "Please confirm that you are willing to relocate to San Francisco", profile
        ))

    def test_dropdown_matching_is_exact_then_unambiguous(self) -> None:
        options = [
            {"ref": "o0", "text": "No"},
            {"ref": "o1", "text": "Yes"},
            {"ref": "o2", "text": "Black or African American"},
        ]
        self.assertEqual(_match_option(options, "YES")["ref"], "o1")
        self.assertEqual(_match_option(options, "Black")["ref"], "o2")
        self.assertIsNone(_match_option([
            {"ref": "o0", "text": "Yes, now"},
            {"ref": "o1", "text": "Yes, later"},
        ], "Yes"))

    def test_dropdown_matching_handles_safe_ats_wording_variants(self) -> None:
        self.assertEqual(_match_option([
            {"ref": "o0", "text": "Associate's Degree"},
            {"ref": "o1", "text": "Bachelor's Degree"},
            {"ref": "o2", "text": "Doctor of Philosophy (Ph.D.)"},
        ], "Bachelor of Computer Science")["ref"], "o1")
        self.assertEqual(_match_option([
            {"ref": "o0", "text": "Employee Referral"},
            {"ref": "o1", "text": "SharkNinja Career Website"},
        ], "Company careers page")["ref"], "o1")
        self.assertEqual(_match_option([
            {"ref": "o0", "text": "Referral"},
            {"ref": "o1", "text": "ID.me Careers page"},
        ], "Company careers page")["ref"], "o1")
        self.assertEqual(_match_option([
            {"ref": "o0", "text": "Male"},
            {"ref": "o1", "text": "Decline To Self Identify"},
        ], "Prefer not to say")["ref"], "o1")
        self.assertEqual(_match_option([
            {"ref": "o0", "text": "Man"},
            {"ref": "o1", "text": "I don't wish to answer"},
        ], "Prefer not to say")["ref"], "o1")
        self.assertEqual(_match_option([
            {"ref": "o0", "text": "Black or of African descent"},
            {"ref": "o1", "text": "White or European"},
        ], "Black or African American")["ref"], "o0")
        self.assertEqual(
            _field_specific_option_value(
                "If you have held a U.S. security clearance in the past, "
                "what clearance level have you held?", "No",
            ),
            "N/A - have never held U.S. security clearance",
        )

    @patch("applyd.apply.tools._ref_locator")
    def test_open_dropdown_is_idempotent_when_options_are_visible(
        self, ref_locator
    ) -> None:
        locator = MagicMock()
        locator.evaluate.return_value = "input"
        locator.get_attribute.return_value = "1"
        ref_locator.return_value = locator
        page = MagicMock()
        page.evaluate.return_value = [{"ref": "o0", "text": "Carleton University"}]
        result = open_dropdown(page, "r16")
        self.assertIn("already open", result)
        locator.click.assert_not_called()

    @patch("applyd.apply.tools._read_options")
    @patch("applyd.apply.tools.open_dropdown")
    @patch("applyd.apply.tools._ref_locator")
    def test_inspect_dropdowns_returns_labels_and_closes_each_menu(
        self, ref_locator, open_mock, read_options
    ) -> None:
        open_mock.return_value = "opened"
        read_options.side_effect = [
            [{"ref": "o0", "text": "Yes"}, {"ref": "o1", "text": "No"}],
            [{"ref": "o0", "text": "LinkedIn"}],
        ]
        locator = MagicMock()
        locator.evaluate.side_effect = ["input", None, "input", None]
        ref_locator.return_value = locator
        page = MagicMock()
        result = inspect_dropdowns(page, ["r25", "r38"])
        self.assertIn("r25: ['Yes', 'No']", result)
        self.assertIn("r38: ['LinkedIn']", result)
        self.assertEqual(open_mock.call_count, 2)
        self.assertEqual(page.keyboard.press.call_count, 2)

    @patch("applyd.apply.tools.pick_option", return_value="ok: picked o7")
    @patch("applyd.apply.tools._read_options")
    @patch("applyd.apply.tools.open_dropdown")
    @patch("applyd.apply.tools._ref_locator")
    def test_select_option_reuses_open_greenhouse_options(
        self, ref_locator, open_mock, read_options, _pick
    ) -> None:
        locator = MagicMock()
        locator.get_attribute.return_value = "1"
        ref_locator.return_value = locator
        read_options.return_value = [
            {"ref": "o7", "text": "Carleton University"}
        ]
        result = select_option(MagicMock(), "r16", "Carleton University")
        self.assertIn("selected 'Carleton University'", result)
        open_mock.assert_not_called()

    @patch("applyd.apply.tools.pick_option", return_value="ok: picked o0")
    @patch("applyd.apply.tools._ref_locator")
    def test_fill_autocomplete_accepts_react_picked_value(
        self, ref_locator, _pick
    ) -> None:
        locator = MagicMock()
        locator.evaluate.side_effect = [False, None, "Ottawa, Ontario, Canada"]
        ref_locator.return_value = locator
        page = MagicMock()
        page.evaluate.return_value = [
            {"ref": "o0", "text": "Ottawa, Ontario, Canada"}
        ]
        result = fill_autocomplete(page, "r9", "Ottawa")
        self.assertIn("picked", result)

    def test_accepted_report_done_stops_later_batched_tool_calls(self) -> None:
        def response(*calls):
            tool_calls = [
                SimpleNamespace(
                    id=f"call-{index}",
                    function=SimpleNamespace(
                        name=name, arguments=json.dumps(arguments)
                    ),
                )
                for index, (name, arguments) in enumerate(calls)
            ]
            message = MagicMock()
            message.tool_calls = tool_calls
            message.content = None
            message.model_dump.return_value = {"role": "assistant"}
            return SimpleNamespace(
                usage=SimpleNamespace(cost=0),
                choices=[SimpleNamespace(message=message)],
            )

        client = MagicMock()
        client.chat.completions.create.side_effect = [
            response(("navigate", {})),
            response(("snapshot", {})),
            response(
                ("report_done", {
                    "status": "review", "note": "review:manual_artifact"
                }),
                ("fill", {"ref": "r1", "value": "must not execute"}),
            ),
        ]

        @contextmanager
        def fake_browser(*_args, **_kwargs):
            yield MagicMock()

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake"}), patch(
            "applyd.apply.runner._make_client", return_value=client
        ), patch(
            "applyd.apply.runner.browser_page", fake_browser
        ), patch(
            "applyd.apply.runner.dispatch",
            side_effect=["ok: loaded", "r1: [input/text *] 'Name'"],
        ) as dispatch_mock, patch(
            "applyd.apply.runner._start_hard_watchdog"
        ) as watchdog, patch(
            "applyd.apply.runner.load_env"
        ), patch(
            "applyd.apply.runner.build_code_reader", return_value=None
        ):
            watchdog.return_value.set.return_value = None
            result = run_apply(
                job_id="job-1", company="Example", title="Engineer",
                job_url="https://example.test/job", resume_pdf_path="resume.pdf",
                profile_md="{}", test_mode=False,
            )

        self.assertEqual(result["status"], "review")
        self.assertEqual(dispatch_mock.call_count, 2)

    def test_submit_confirmation_overrides_incorrect_model_downgrade(self) -> None:
        def response(*calls):
            tool_calls = [
                SimpleNamespace(
                    id=f"call-{index}",
                    function=SimpleNamespace(
                        name=name, arguments=json.dumps(arguments)
                    ),
                )
                for index, (name, arguments) in enumerate(calls)
            ]
            message = MagicMock()
            message.tool_calls = tool_calls
            message.content = None
            message.model_dump.return_value = {"role": "assistant"}
            return SimpleNamespace(
                usage=SimpleNamespace(cost=0),
                choices=[SimpleNamespace(message=message)],
            )

        client = MagicMock()
        client.chat.completions.create.side_effect = [
            response(("navigate", {})),
            response(("snapshot", {})),
            response(("preflight", {
                "answerable_required_labels": ["Name"], "missing_fields": []
            })),
            response(("submit", {"ref": "r9"})),
            response(("report_done", {
                "status": "skipped", "note": "gated:email_verification"
            })),
        ]

        @contextmanager
        def fake_browser(*_args, **_kwargs):
            yield MagicMock()

        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake"}), patch(
            "applyd.apply.runner._make_client", return_value=client
        ), patch(
            "applyd.apply.runner.browser_page", fake_browser
        ), patch(
            "applyd.apply.runner.dispatch",
            side_effect=[
                "ok: loaded",
                "r9: [button/submit *] 'Submit'",
                "ok: submission_confirmed via r9 after email verification",
            ],
        ), patch(
            "applyd.apply.runner._start_hard_watchdog"
        ) as watchdog, patch(
            "applyd.apply.runner.load_env"
        ), patch(
            "applyd.apply.runner.build_code_reader", return_value=None
        ):
            watchdog.return_value.set.return_value = None
            result = run_apply(
                job_id="job-2", company="Example", title="Engineer",
                job_url="https://example.test/job", resume_pdf_path="resume.pdf",
                profile_md="{}", test_mode=False,
            )

        self.assertEqual(result["status"], "applied")
        self.assertIn("submission_confirmed", result["note"])

    @patch("applyd.apply.tools.pick_option", return_value="ok: picked o0")
    @patch("applyd.apply.tools._ref_locator")
    @patch("applyd.apply.tools._read_options")
    @patch("applyd.apply.tools.open_dropdown", return_value="opened r4")
    def test_select_option_inspects_before_typing(
        self, _open, read_options, ref_locator, pick_option_mock
    ) -> None:
        read_options.return_value = [
            {"ref": "o0", "text": "No"},
            {"ref": "o1", "text": "Yes"},
        ]
        result = select_option(MagicMock(), "r4", "Yes")
        self.assertIn("selected 'Yes'", result)
        ref_locator.return_value.fill.assert_not_called()
        pick_option_mock.assert_called_once()

    def test_boolean_value_matches_one_long_visible_option(self) -> None:
        options = [
            {"ref": "o0", "text": "Yes, I will require visa sponsorship now or in the future."},
            {"ref": "o1", "text": "No, I do not require visa sponsorship now or in the future."},
        ]
        self.assertEqual("o1", _match_option(options, "No")["ref"])

    def test_residence_relative_legal_guard_uses_profile_country(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Are you legally authorized to work in the country you are based in?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {
            "address_country": "Canada", "address_country_code": "CA",
            "work_authorization": {
                "CA": {"authorized": True, "requires_sponsorship": False},
                "US": {"authorized": False, "requires_sponsorship": True},
            },
        }
        self.assertIsNone(_select_profile_guard(
            page, "r1", "Yes", profile, "", ["United States"],
        ))
        self.assertIn("false denial of CA work authorization", _select_profile_guard(
            page, "r1", "No", profile, "", ["United States"],
        ) or "")

    def test_ukraine_location_is_not_misclassified_as_uk(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Are you legally authorized to work in the country you are based in?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {
            "address_country": "Canada", "address_country_code": "CA",
            "work_authorization": {
                "CA": {"authorized": True, "requires_sponsorship": False},
                "UK": {"authorized": False, "requires_sponsorship": True},
            },
        }
        self.assertIsNone(_select_profile_guard(
            page, "r1", "Yes", profile, "", ["Czechia", "Ukraine", "Hungary"],
        ))

    def test_click_guard_recognizes_us_before_question_mark(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "If located in the US, are you currently authorized to work in the US?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
            "data-applyd-option": "No",
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False, "requires_sponsorship": True,
        }}}
        self.assertIsNone(_profile_click_guard(page, "r17", profile))

    def test_relative_legal_guard_reads_selected_work_country(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        page.evaluate.return_value = ["Canada"]
        question = "Are you authorized to work in the location(s) you selected in your previous response?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {"work_authorization": {"CA": {
            "authorized": True, "requires_sponsorship": False,
        }}}
        self.assertIsNone(_select_profile_guard(
            page, "r54", "Yes", profile, "", [],
        ))

    def test_city_only_us_job_location_is_recognized_by_legal_guard(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Are you legally authorized to work in the country where this role is located?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False, "requires_sponsorship": True,
        }}}
        self.assertIsNone(_select_profile_guard(
            page, "r1", "No", profile, "", ["San Francisco"],
        ))

    @patch("applyd.apply.tools.pick_option", return_value="ok: picked o8")
    @patch("applyd.apply.tools._ref_locator")
    @patch("applyd.apply.tools._read_options")
    @patch("applyd.apply.tools.open_dropdown", return_value="opened r4")
    def test_select_option_searches_only_after_initial_options_miss(
        self, _open, read_options, ref_locator, pick_option_mock
    ) -> None:
        read_options.side_effect = [
            [{"ref": "o0", "text": "Aalborg University"}],
            [{"ref": "o8", "text": "Carleton University"}],
        ]
        locator = MagicMock()
        locator.evaluate.return_value = "input"
        locator.get_attribute.return_value = "combobox"
        ref_locator.return_value = locator
        page = MagicMock()
        result = select_option(page, "r4", "Carleton University")
        self.assertIn("selected 'Carleton University'", result)
        locator.click.assert_called_once_with(timeout=8000)
        locator.fill.assert_called_once_with("", timeout=8000)
        locator.press_sequentially.assert_called_once_with(
            "Carleton University", delay=35, timeout=20000
        )
        self.assertEqual(read_options.call_count, 2)
        pick_option_mock.assert_called_once()

    @patch("applyd.apply.tools.pick_option")
    @patch("applyd.apply.tools._ref_locator")
    @patch("applyd.apply.tools._read_options")
    @patch("applyd.apply.tools.open_dropdown", return_value="opened r4")
    def test_failed_greenhouse_catalog_search_clears_filter_for_fallback(
        self, _open, read_options, ref_locator, pick_option_mock
    ) -> None:
        read_options.side_effect = [
            [{"ref": "o0", "text": "Abertay University"}],
            [],
        ]
        locator = MagicMock()
        locator.evaluate.return_value = "input"
        locator.get_attribute.return_value = "combobox"
        ref_locator.return_value = locator
        page = MagicMock()

        result = select_option(page, "r29", "Carleton University")

        self.assertIn("no unambiguous match", result)
        self.assertEqual(locator.fill.call_count, 2)
        locator.fill.assert_called_with("", timeout=8000)
        page.wait_for_timeout.assert_any_call(500)
        pick_option_mock.assert_not_called()

    def test_snapshot_surfaces_blocking_captcha_frame(self) -> None:
        page = MagicMock()
        frame = MagicMock()
        frame.url = "https://geo.captcha-delivery.com/interstitial/?cid=redacted"
        page.frames = [frame]
        result = snapshot(page)
        self.assertIn("GATE DETECTED: CAPTCHA", result)
        page.evaluate.assert_not_called()

    def test_snapshot_surfaces_required_video_before_filling(self) -> None:
        page = MagicMock()
        page.frames = []
        page.evaluate.return_value = [{
            "ref": "r4", "role": "input", "type": "text",
            "label": "Record a video describing why you are the best person",
            "required": True, "value": "",
        }]
        self.assertIn("GATE DETECTED: MANUAL ARTIFACT", snapshot(page))

    def test_snapshot_recovers_lever_custom_question_labels(self) -> None:
        self.assertIn("li.application-question", _SNAPSHOT_JS)
        self.assertIn(".application-label", _SNAPSHOT_JS)

    def test_snapshot_marks_selected_choice_without_revealing_value(self) -> None:
        page = MagicMock()
        page.frames = []
        page.evaluate.return_value = [{
            "ref": "r28", "role": "input", "type": "checkbox",
            "label": "Work country — Canada", "required": True,
            "value": "on", "selected": True,
        }]
        result = snapshot(page)
        self.assertIn("selected", result)

    def test_unknown_uk_authorization_selection_is_blocked(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.return_value = (
            "Will you need a visa to work in the United Kingdom?"
        )
        result = _select_profile_guard(
            page, "r23", "No", {"work_authorization": {}}, "", ["London, UK"]
        )
        self.assertIn("not in the structured profile", result or "")

    def test_foreign_resident_cannot_select_a_fabricated_us_state(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.return_value = "Which US state are you located in?"
        profile = {
            "address_region": "Ontario",
            "address_country": "Canada",
            "address_country_code": "CA",
        }
        result = _select_profile_guard(page, "r24", "Idaho", profile, "", [])
        self.assertIn("refused fabricated U.S. state", result or "")
        self.assertIsNone(_select_profile_guard(
            page, "r24", "Not in the US", profile, "", []
        ))

    def test_us_work_authorization_claim_must_match_profile(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.return_value = (
            "Which best describes your current U.S. work authorization status?"
        )
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        result = _select_profile_guard(
            page,
            "r24",
            "I am authorized to work in the U.S. through another status or "
            "work authorization (H1B, F1, OPT, CPT, etc).",
            profile,
            "",
            ["United States"],
        )
        self.assertIn("refused unsupported US work authorization claim", result or "")
        self.assertIsNone(_select_profile_guard(
            page,
            "r24",
            "I am not currently authorized to work in the United States.",
            profile,
            "",
            ["United States"],
        ))

    def test_sponsorship_yes_is_not_misread_as_authorization_yes(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": (
                "Will you now or in the future require employer sponsorship "
                "to work in the United States?"
            ),
            "data-applyd-label": (
                "Will you now or in the future require employer sponsorship "
                "to work in the United States? — Yes"
            ),
        }.get(name)
        page.locator.return_value.first = locator
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        self.assertIsNone(_select_profile_guard(
            page, "r30", "Yes", profile, "", ["United States"]
        ))
        self.assertIn("no-sponsorship claim", _select_profile_guard(
            page, "r30", "No", profile, "", ["United States"]
        ) or "")
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": (
                "Will you now or in the future require employer sponsorship "
                "to work in the United States?"
            ),
            "data-applyd-option": "Yes",
            "data-applyd-label": (
                "Will you now or in the future require employer sponsorship "
                "to work in the United States? — Yes"
            ),
        }.get(name)
        self.assertIsNone(_profile_click_guard(page, "r30", profile))

    def test_pylon_short_no_option_uses_full_question_for_us_guard(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": (
                "Will you now or in the future require sponsorship for employment "
                "visa status (e.g., H-1B visa status)?"
            ),
            "data-applyd-option": "No",
            "data-applyd-label": "No",
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        result = _profile_click_guard(page, "r15", profile)
        self.assertIn("no-sponsorship claim", result or "")
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": (
                "Will you now or in the future require sponsorship for employment "
                "visa status (e.g., H-1B visa status)?"
            ),
            "data-applyd-option": "Yes",
            "data-applyd-label": "Yes",
        }.get(name)
        self.assertIsNone(_profile_click_guard(page, "r14", profile))

    def test_authorization_question_can_mention_sponsorship_help(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = (
            "Are you currently authorized to work in the United States? "
            "Retell AI DOES assist with visa sponsorship, so please feel free "
            "to share your current status."
        )
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-option": "No",
            "data-applyd-label": f"{question} — No",
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        self.assertIsNone(_profile_click_guard(page, "r11", profile))

    def test_lambda_sponsorship_question_is_not_treated_as_authorization(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = (
            "Lambda may agree to sponsor individuals to obtain work authorization "
            "such as H-1B, TN, or O-1 status. "
            "Will you now or in the future require sponsorship from Lambda to "
            "maintain employment authorization?"
        )
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-option": "Yes",
            "data-applyd-label": f"{question} — Yes",
        }.get(name)
        self.assertIsNone(_profile_click_guard(page, "r18", profile))
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-option": "No",
            "data-applyd-label": f"{question} — No",
        }.get(name)
        self.assertIn(
            "no-sponsorship claim",
            _profile_click_guard(page, "r19", profile) or "",
        )

    def test_authorization_dropdown_blocks_no_sponsorship_option(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": (
                "Are you authorized to work lawfully in the United States?"
            ),
            "data-applyd-label": (
                "Are you authorized to work lawfully in the United States?"
            ),
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        result = _select_profile_guard(
            page,
            "r24",
            "No, I do not require sponsorship either now OR in the future",
            profile,
            "",
            ["Seattle, WA, USA"],
        )
        self.assertIn("no-sponsorship claim", result or "")

    def test_generic_sponsorship_dropdown_uses_us_state_job_location(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Will you require any Visa sponsorship now or in the future?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}

        result = _select_profile_guard(
            page, "r26", "No", profile, "", ["Chicago, IL"]
        )

        self.assertIn("false US no-sponsorship claim", result or "")

    def test_employment_eligibility_status_blocks_false_permanent_authorization(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "Employment eligibility status*",
            "data-applyd-label": "Employment eligibility status*",
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        self.assertIn(
            "refused unsupported US work authorization claim",
            _select_profile_guard(
                page,
                "r26",
                "No. already has permanent work authorization",
                profile,
                "",
                ["Chicago, IL", "NYC"],
            ) or "",
        )
        self.assertIsNone(_select_profile_guard(
            page,
            "r26",
            "Yes, will require firm sponsorship",
            profile,
            "",
            ["Chicago, IL", "NYC"],
        ))

    def test_generic_sponsorship_radio_uses_us_state_job_location(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Will you require any Visa sponsorship now or in the future?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-option": "No",
            "data-applyd-label": f"{question} — No",
        }.get(name)
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}

        result = _profile_click_guard(
            page, "r26", profile, ["Chicago, IL"]
        )

        self.assertIn("false US no-sponsorship claim", result or "")

    @patch("applyd.apply.tools._ref_locator")
    def test_raw_pick_cannot_bypass_us_state_sponsorship_guard(
        self, ref_locator
    ) -> None:
        question = "Will you require any Visa sponsorship now or in the future?"
        option_locator = MagicMock()
        option_locator.evaluate.return_value = "div"
        option_locator.inner_text.return_value = "No"
        target_locator = MagicMock()
        target_locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        ref_locator.side_effect = lambda _page, ref: (
            option_locator if ref == "o0" else target_locator
        )
        page = MagicMock()
        page.evaluate.return_value = {"ref": "r26", "label": question}
        profile = {"work_authorization": {"US": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}

        result = pick_option(
            page, "o0", profile, job_locations=["Chicago, IL"]
        )

        self.assertIn("false US no-sponsorship claim", result or "")
        option_locator.click.assert_not_called()

    @patch("applyd.apply.tools._ref_locator")
    def test_raw_pick_rejects_unsupported_tn_status_claim(
        self, ref_locator
    ) -> None:
        question = "Do you need visa sponsorship now or in future?"
        option_locator = MagicMock()
        option_locator.evaluate.return_value = "div"
        option_locator.inner_text.return_value = (
            "I hold a TN visa and can work for Unlimited with a new employer "
            "petition, or I am a Canadian Citizen eligible for a TN1A visa"
        )
        target_locator = MagicMock()
        target_locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        ref_locator.side_effect = lambda _page, ref: (
            option_locator if ref == "o6" else target_locator
        )
        page = MagicMock()
        page.evaluate.return_value = {"ref": "r12", "label": question}
        profile = {
            "citizenships": ["NG"],
            "work_authorization": {"US": {
                "authorized": False,
                "requires_sponsorship": True,
                "visa_status": None,
                "sponsorship_route": "H-1B",
            }},
        }

        result = pick_option(
            page, "o6", profile, job_locations=["San Francisco, CA"]
        )

        self.assertIn("unsupported US work authorization claim", result or "")
        option_locator.click.assert_not_called()

    def test_residence_radio_blocks_false_remote_city_claim(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        profile = {
            "address_city": "Ottawa",
            "address_region": "Ontario",
            "address_country": "Canada",
        }
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "Are you located in the greater Seattle area?",
            "data-applyd-option": "Yes",
            "data-applyd-label": "Are you located in the greater Seattle area? — Yes",
        }.get(name)
        self.assertIn(
            "refused unsupported residence claim",
            _profile_click_guard(page, "r1", profile) or "",
        )
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "Are you located in Ottawa?",
            "data-applyd-option": "No",
            "data-applyd-label": "Are you located in Ottawa? — No",
        }.get(name)
        self.assertIn(
            "refused false residence denial",
            _profile_click_guard(page, "r2", profile) or "",
        )

    def test_combined_residence_or_relocation_allows_truthful_yes(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = (
            "This position requires you to work onsite at our office in Austin, TX. "
            "Do you reside in Austin or are you willing to relocate? If not, where "
            "are you located?"
        )
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-option": "Yes",
            "data-applyd-label": f"{question} — Yes",
        }.get(name)
        profile = {
            "address_city": "Ottawa",
            "address_region": "Ontario",
            "address_country": "Canada",
            "employment_preferences": {
                "willing_to_relocate": True,
                "willing_to_work_onsite": True,
            },
        }
        self.assertIsNone(_profile_click_guard(page, "r1", profile))

    def test_combined_us_canada_authorization_with_conflicting_facts_is_blocked(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Are you legally authorized to work in the U.S. or Canada?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-option": "No",
            "data-applyd-label": f"{question} — No",
        }.get(name)
        profile = {"work_authorization": {
            "US": {"authorized": False, "requires_sponsorship": True},
            "CA": {"authorized": True, "requires_sponsorship": False},
        }}
        self.assertIn("mixed-jurisdiction", _profile_click_guard(page, "r1", profile) or "")

    def test_saved_exact_answer_settles_mixed_jurisdiction_question(self) -> None:
        question = "Are you legally authorized to work in the U.S. or Canada?*"
        profile = {
            "work_authorization": {
                "US": {"authorized": False, "requires_sponsorship": True},
                "CA": {"authorized": True, "requires_sponsorship": False},
            },
            "historical_application_answers": {
                "Are you legally authorized to work in the U.S. or Canada?": True,
            },
        }
        for option, blocked in (("Yes", False), ("No", True)):
            page = MagicMock()
            locator = MagicMock()
            page.locator.return_value.first = locator
            locator.get_attribute.side_effect = lambda name, option=option: {
                "data-applyd-question": question,
                "data-applyd-option": option,
                "data-applyd-label": f"{question} — {option}",
            }.get(name)
            result = _profile_click_guard(page, "r1", profile)
            if blocked:
                self.assertIn("contradicts the saved answer", result or "")
            else:
                self.assertIsNone(result)

    def test_interview_recording_consent_requires_explicit_profile_value(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Do you consent to interview recording?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-option": "Yes, I consent to be recorded",
            "data-applyd-label": f"{question} — Yes, I consent to be recorded",
        }.get(name)
        self.assertIn("recording consent is not in", _profile_click_guard(
            page, "r1", {"application_policy": {}}) or "")

    def test_remote_only_option_is_blocked_when_profile_allows_office_work(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = "Where do you plan to work from?"
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {
            "employment_preferences": {
                "willing_to_work_onsite": True,
                "willing_to_work_hybrid": True,
                "willing_to_work_remote": True,
                "willing_to_work_any_onsite_schedule": True,
            },
        }
        result = _select_profile_guard(
            page,
            "r29",
            "None of the above - I am only looking for a remote role",
            profile,
            "",
            [],
        )
        self.assertIn("refused false remote-only preference", result or "")
        self.assertIsNone(
            _select_profile_guard(page, "r29", "Remote", profile, "", [])
        )

    def test_experience_range_requires_structured_years(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "How many years of Python experience do you have?",
            "data-applyd-label": "How many years of Python experience do you have?",
        }.get(name)
        self.assertIn(
            "experience duration is not grounded",
            _select_profile_guard(
                page, "r1", "3-5 years", {"first_name": "Jane"}, "", []
            ) or "",
        )

    def test_experience_range_must_match_structured_years(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": (
                "How many years of professional software engineering experience do you have?"
            ),
            "data-applyd-label": (
                "How many years of professional software engineering experience do you have?"
            ),
        }.get(name)
        profile = {"years_professional_experience": 1}
        self.assertIsNone(
            _select_profile_guard(page, "r1", "1-3 years", profile, "", [])
        )
        self.assertIn(
            "refused experience range",
            _select_profile_guard(page, "r1", "3-5 years", profile, "", []) or "",
        )

    def test_degree_selection_allows_generic_level_but_blocks_substitution(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "Degree",
            "data-applyd-label": "Degree",
        }.get(name)
        profile = {"degree": "Bachelor of Computer Science"}
        self.assertIsNone(
            _select_profile_guard(page, "r1", "Bachelor's", profile, "", [])
        )
        self.assertIsNone(
            _select_profile_guard(
                page, "r1", "Bachelor's Degree", profile, "", []
            )
        )
        self.assertIn(
            "refused credential substitution",
            _select_profile_guard(
                page, "r1", "Bachelor of Science", profile, "", []
            ) or "",
        )

    def test_degree_guard_does_not_treat_boolean_answers_as_degree_names(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        profile = {"degree": "Bachelor of Computer Science",
                   "academic_status": {"level": "bachelors", "status": "in_progress"}}
        boolean_questions = (
            "Have you received, or are you currently pursuing, a degree in computer science?",
            "This role requires a completed bachelor's degree. Does this apply to you?",
            "I acknowledge that I meet most of the required qualifications.",
        )
        for question in boolean_questions:
            locator.get_attribute.side_effect = lambda name, q=question: {
                "data-applyd-question": q,
                "data-applyd-label": q,
            }.get(name)
            with self.subTest(question=question):
                self.assertIsNone(
                    _select_profile_guard(page, "r1", "No", profile, "", [])
                )

    def test_us_citizenship_radio_is_grounded_by_structured_citizenships(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": (
                "Due to contractual restrictions, only US Citizens will be "
                "considered for this position."
            ),
            "data-applyd-label": "Only US Citizens will be considered — No",
        }.get(name)
        profile = {"citizenships": ["NG"]}
        self.assertIsNone(
            _select_profile_guard(page, "r1", "No, I am not a US Citizen", profile, "", [])
        )
        self.assertIn(
            "refused unsupported US citizenship claim",
            _select_profile_guard(page, "r1", "Yes, I am a US Citizen", profile, "", []) or "",
        )
        self.assertTrue(_profile_already_answers(
            "Only US Citizens will be considered for this position.", profile,
        ))

    def test_masters_interest_radio_requires_explicit_preference(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = (
            "This position offers full-time employment while gaining a "
            "Master's degree."
        )
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {"degree": "Bachelor of Computer Science"}
        self.assertIn(
            "is not in the structured profile",
            _select_profile_guard(
                page, "r1", "No, I am not interested in gaining a Master's degree",
                profile, "", [],
            ) or "",
        )
        profile["employment_preferences"] = {
            "willing_to_pursue_masters_while_working": False,
        }
        self.assertIsNone(
            _select_profile_guard(
                page, "r1", "No, I am not interested in gaining a Master's degree",
                profile, "", [],
            )
        )
        self.assertIn(
            "refused contradictory Master's-interest answer",
            _select_profile_guard(
                page, "r1", "Yes, I am interested in gaining a Master's degree",
                profile, "", [],
            ) or "",
        )

    def test_degree_focus_radio_uses_explicit_focus_areas(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        question = (
            "Does your degree focus on hardware, device physics, stochastic "
            "or analog computing, or machine learning systems?"
        )
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": question,
            "data-applyd-label": question,
        }.get(name)
        profile = {"degree_focus_areas": ["machine_learning_systems"]}
        self.assertIsNone(
            _select_profile_guard(page, "r1", "Yes", profile, "", [])
        )
        self.assertIn(
            "contradicts structured degree_focus_areas",
            _select_profile_guard(page, "r1", "No", profile, "", []) or "",
        )
        self.assertTrue(_profile_already_answers(question, profile))

    def test_privacy_ack_and_recruiting_messages_use_application_policy(self) -> None:
        profile = {"application_policy": {
            "ordinary_accuracy_attestation": "authorized",
        }}
        self.assertTrue(_profile_already_answers(
            "Applicant Privacy Acknowledgement *", profile,
        ))
        sms_question = "Would you like to receive communications via SMS and/or WhatsApp?"
        self.assertFalse(_profile_already_answers(sms_question, profile))

        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": sms_question,
            "data-applyd-label": sms_question,
        }.get(name)
        self.assertIn(
            "recruiting communications consent is not in the structured profile",
            _select_profile_guard(page, "r1", "No", profile, "", []) or "",
        )
        profile["application_policy"]["sms_recruiting_consent"] = False
        self.assertIsNone(
            _select_profile_guard(page, "r1", "No", profile, "", [])
        )
        self.assertIn(
            "refused contradictory recruiting communications answer",
            _select_profile_guard(page, "r1", "Yes", profile, "", []) or "",
        )

        marketing_question = (
            "You can choose to receive recruitment marketing communications "
            "from us, including updates on future job opportunities"
        )
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": marketing_question,
            "data-applyd-label": marketing_question,
        }.get(name)
        self.assertFalse(_profile_already_answers(marketing_question, profile))
        profile["application_policy"]["recruiting_communications_consent"] = False
        self.assertTrue(_profile_already_answers(marketing_question, profile))
        self.assertIsNone(
            _select_profile_guard(page, "r1", "No", profile, "", [])
        )
        self.assertIn(
            "refused contradictory recruiting communications answer",
            _select_profile_guard(page, "r1", "Yes", profile, "", []) or "",
        )

    @patch("applyd.apply.tools._is_submit_control", return_value=False)
    @patch("applyd.apply.tools._click_with_overlay_fallback", return_value="clicked r2")
    @patch("applyd.apply.tools._profile_click_guard")
    def test_click_many_surfaces_partial_guard_failure_as_error(
        self, guard, _click, _submit
    ) -> None:
        guard.side_effect = [
            "error: click r1: answer is not in the structured profile; send to review",
            None,
        ]
        result = click_many(MagicMock(), ["r1", "r2"], {})
        self.assertTrue(result.startswith("error: click_many"))
        self.assertIn("ok: clicked r2", result)
        self.assertEqual(
            _terminal_tool_verdict("click_many", result),
            ("review", "review:missing_info | consequential answer is not in profile"),
        )

    def test_degree_preflight_does_not_hide_masters_interest_gap(self) -> None:
        profile = {
            "degree": "Bachelor of Computer Science",
            "expected_grad_date": "2027-04",
        }
        self.assertFalse(_profile_already_answers(
            "This position offers full-time employment while gaining a "
            "Master's degree. Are you interested?",
            profile,
        ))
        self.assertTrue(_profile_already_answers(
            "Which degree are you currently pursuing?",
            profile,
        ))
        self.assertTrue(_profile_already_answers(
            "This role is only open to candidates who have already completed "
            "their bachelor's degree and are no longer enrolled. Does this "
            "apply to you?",
            profile,
        ))

    def test_grounded_address_and_current_company_fill_values(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        profile = {
            "address_line1": "123 Main Street",
            "current_company": "Carleton University (student)",
        }
        locator.evaluate.return_value = "Street Address:*"
        self.assertEqual(
            _grounded_fill_value(page, "r1", "invented", profile)[0],
            "123 Main Street",
        )
        locator.evaluate.return_value = "Current company"
        self.assertEqual(
            _grounded_fill_value(page, "r2", "invented", profile)[0],
            "Carleton University (student)",
        )

    def test_ai_tool_experience_rejects_unsupported_product_and_frequency(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "Please tell us about your experience using AI tools"
        with self.assertRaisesRegex(ValueError, "unsupported .*claims"):
            _grounded_fill_value(
                page,
                "r1",
                "I use Claude Code daily.",
                {"first_name": "Jane"},
                "Built resume tooling with the Claude API.",
            )

    def test_ai_tool_experience_allows_resume_grounded_product(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "Please tell us about your experience using AI tools"
        value = "I built resume tooling with the Claude API."
        self.assertEqual(
            _grounded_fill_value(
                page, "r1", value, {"first_name": "Jane"},
                "Built resume tooling with the Claude API.",
            )[0],
            value,
        )

    def test_creative_answer_cannot_invent_personal_timeline(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = (
            "Tell us something about yourself that is not on your resume"
        )
        with self.assertRaisesRegex(ValueError, "unsupported autobiographical"):
            _grounded_fill_value(
                page, "r1",
                "In high school, I wrote scripts to reconcile school fees.",
                {"first_name": "Jane"},
                "Automated tip reconciliation in Python.",
            )

    def test_self_taught_history_requires_explicit_evidence(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = (
            "What is the last technical topic you taught yourself on your own time?"
        )
        with self.assertRaisesRegex(ValueError, "self-directed learning history"):
            _grounded_fill_value(
                page, "r1", "I taught myself Go last summer.",
                {"first_name": "Jane"}, "Built webhook handlers in Go.",
            )

    def test_recent_reading_cannot_be_invented(self) -> None:
        page = MagicMock()
        page.locator.return_value.first.evaluate.return_value = (
            "What's the most interesting paper, blog post, or documentation you've read in the past month?"
        )
        with self.assertRaisesRegex(ValueError, "recent reading history"):
            _grounded_fill_value(page, 'r1', 'Last month I read an invented article.',
                                 {'first_name':'Jane'}, 'Built a realtime application.')
        saved = 'I read the official Python asyncio documentation.'
        value, _ = _grounded_fill_value(page, 'r1', 'invented',
                                       {'recent_reading_response':saved})
        self.assertEqual(value, saved)

    def test_explicit_policy_allows_only_verified_required_narrative(self) -> None:
        page = MagicMock()
        label = "What's the most interesting paper you've read in the past month?"
        profile = {'application_policy': {'required_narrative_invention': True}}
        story = 'Last month I read an article about realtime collaboration.'
        page.locator.return_value.first.evaluate.side_effect = [label, True]
        self.assertEqual(_grounded_fill_value(page, 'r1', story, profile)[0], story)
        page.locator.return_value.first.evaluate.side_effect = [label, False]
        with self.assertRaisesRegex(ValueError, 'optional narrative'):
            _grounded_fill_value(page, 'r1', story, profile)
        page.locator.return_value.first.evaluate.side_effect = [label, None]
        with self.assertRaisesRegex(ValueError, 'recent reading history'):
            _grounded_fill_value(page, 'r1', story, profile)

    def test_narrative_permission_does_not_cover_core_factual_text(self) -> None:
        from applyd.apply.tools import _narrative_question
        for label in [
            'Tell us about your work authorization and sponsorship needs',
            'Tell us about your degree and graduation date',
            'Describe a time you held a security clearance',
            'Tell us about how many years of Python experience you have',
        ]:
            self.assertFalse(_narrative_question(label), label)

    def test_optional_narrative_fill_does_not_mutate_field(self) -> None:
        from applyd.apply.tools import fill
        page = MagicMock()
        loc = page.locator.return_value.first
        loc.evaluate.side_effect = ['Why do you want this role?', False]
        result = fill(page, 'r1', 'A composed answer.',
                      {'application_policy': {'required_narrative_invention': True}})
        self.assertTrue(result.startswith('skipped:'), result)
        loc.fill.assert_not_called()

    def test_learning_sources_require_structured_profile(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = "How do you stay current with AI advancements?"
        with self.assertRaisesRegex(ValueError, "learning sources"):
            _grounded_fill_value(
                page, "r1", "I follow several technical blogs.",
                {"first_name": "Jane"}, "Built an ML service.",
            )

    def test_live_production_story_requires_resume_evidence(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.evaluate.return_value = (
            "Give an example of a live production issue with a client."
        )
        with self.assertRaisesRegex(ValueError, "production/client incident history"):
            _grounded_fill_value(
                page, "r1", "I was on call when a client system failed.",
                {"first_name": "Jane"}, "Optimized a data pipeline.",
            )

    def test_plain_text_sponsorship_answer_is_runner_grounded(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        locator.evaluate.return_value = (
            "Do you now or will you in the future require employer "
            "sponsorship to work in the United States?"
        )
        page.locator.return_value.first = locator
        value, note = _grounded_fill_value(page, "r21", "No", {
            "work_authorization": {"US": {
                "authorized": False,
                "requires_sponsorship": True,
            }}
        })
        self.assertEqual(value, "Yes")
        self.assertIn("grounded US sponsorship", note or "")

    def test_plain_text_sponsorship_uses_us_state_job_location(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        locator.evaluate.return_value = (
            "Will you require any Visa sponsorship now or in the future?"
        )
        page.locator.return_value.first = locator
        value, note = _grounded_fill_value(
            page,
            "r21",
            "No",
            {"work_authorization": {"US": {
                "authorized": False,
                "requires_sponsorship": True,
            }}},
            job_locations=["Chicago, IL"],
        )

        self.assertEqual(value, "Yes")
        self.assertIn("grounded US sponsorship", note or "")

    @patch("applyd.apply.tools.pick_option", return_value="ok: picked o1")
    @patch("applyd.apply.tools._read_options")
    @patch("applyd.apply.tools.open_dropdown", return_value="opened r44")
    @patch("applyd.apply.tools._ref_locator")
    def test_referral_dropdown_uses_configured_fallback(
        self, ref_locator, _open, read_options, pick_option_mock
    ) -> None:
        locator = MagicMock()
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-label": "How did you hear about us?",
            "data-applyd-combobox-open": None,
            "role": "combobox",
        }.get(name)
        ref_locator.return_value = locator
        read_options.return_value = [
            {"ref": "o0", "text": "LinkedIn"},
            {"ref": "o1", "text": "Indeed"},
        ]
        page = MagicMock()
        result = select_option(
            page, "r44", "Company careers page",
            profile={"application_policy": {
                "required_referral_source_fallbacks": [
                    "Company careers page", "LinkedIn", "Indeed", "Other",
                ]
            }},
        )
        self.assertIn("selected 'LinkedIn'", result)
        pick_option_mock.assert_called_once()
        self.assertEqual(pick_option_mock.call_args.args[:2], (page, "o0"))

    def test_uk_radio_cannot_claim_a_temporary_work_visa(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "Please confirm your right to work status",
            "data-applyd-option": (
                "I hold another type of visa that gives me the temporary right "
                "to work in the UK and I will require company visa sponsorship"
            ),
            "data-applyd-label": (
                "Please confirm your right to work status — I hold another type "
                "of visa that gives me the temporary right to work in the UK"
            ),
        }.get(name)
        profile = {"work_authorization": {"UK": {
            "authorized": False,
            "requires_sponsorship": True,
        }}}
        result = _profile_click_guard(page, "r12", profile)
        self.assertIn("refused unsupported UK work authorization claim", result or "")

        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-question": "Please confirm your right to work status",
            "data-applyd-option": (
                "I currently do not have the right to work in the UK and would "
                "require company visa sponsorship"
            ),
            "data-applyd-label": (
                "Please confirm your right to work status — I currently do not "
                "have the right to work in the UK and require sponsorship"
            ),
        }.get(name)
        self.assertIsNone(_profile_click_guard(page, "r13", profile))

    def test_known_uk_authorization_is_answerable(self) -> None:
        profile = {"work_authorization": {
            "UK": {
                "authorized": False,
                "requires_sponsorship": True,
                "work_permit": False,
            }
        }}
        self.assertTrue(_profile_already_answers(
            "Are you legally permitted to work in the UK?", profile
        ))
        self.assertTrue(_profile_already_answers(
            "Will you require sponsorship in the United Kingdom?", profile
        ))
        self.assertTrue(_profile_already_answers(
            "Please confirm your right to work status",
            profile,
            job_locations=["London, United Kingdom"],
        ))

    def test_maven_recruitment_event_answer_is_grounded(self) -> None:
        profile = {
            "background_defaults": {
                "recruitment_events": {"Maven Securities": []},
            },
            "application_policy": {
                "ordinary_accuracy_attestation": "authorized",
            },
        }
        self.assertTrue(_profile_already_answers(
            "Have you attended a Maven recruitment event this year?",
            profile,
            company="Maven Securities",
        ))
        self.assertTrue(_profile_already_answers(
            "Please select which event you attended or select N/A",
            profile,
            company="Maven Securities",
        ))
        self.assertTrue(_profile_already_answers(
            "Recruitment Privacy Notice",
            profile,
            company="Maven Securities",
        ))

        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.side_effect = lambda name: {
            "data-applyd-label": (
                "Have you attended a Maven recruitment event this year?"
            ),
            "data-applyd-question": (
                "Have you attended a Maven recruitment event this year?"
            ),
        }.get(name)
        self.assertIsNone(_select_profile_guard(
            page, "r32", "No", profile, "", [], "Maven Securities"
        ))
        self.assertIn("refused recruitment-event answer", _select_profile_guard(
            page, "r32", "Yes", profile, "", [], "Maven Securities"
        ) or "")

    @patch("applyd.apply.tools._ref_locator")
    def test_raw_event_pick_cannot_invent_attendance(self, ref_locator) -> None:
        locator = MagicMock()
        locator.evaluate.return_value = "div"
        locator.inner_text.return_value = "Yes"
        ref_locator.return_value = locator
        page = MagicMock()
        page.evaluate.return_value = (
            "Have you attended a Maven recruitment event this year?"
        )
        profile = {"background_defaults": {
            "recruitment_events": {"Maven Securities": []},
        }}
        result = pick_option(
            page, "o0", profile, company="Maven Securities"
        )
        self.assertIn("refused recruitment-event answer", result)
        locator.click.assert_not_called()

    def test_unsupported_excel_yes_is_blocked(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.return_value = (
            "Do you have hands-on experience working with Excel?"
        )
        result = _select_profile_guard(
            page, "r30", "Yes", {"work_authorization": {}}, "Python and SQL", []
        )
        self.assertIn("refused unsupported Yes", result or "")

    def test_brightdata_solver_uses_custom_cdp_command(self) -> None:
        page = MagicMock()
        session = page.context.new_cdp_session.return_value
        session.send.return_value = {"status": "solve_finished"}
        status, _detail = _solve_brightdata_captcha(page)
        self.assertEqual(status, "solve_finished")
        page.context.new_cdp_session.assert_called_once_with(page)
        session.send.assert_called_once_with(
            "Captcha.solve", {"detectTimeout": 30_000}
        )

    def test_navigation_uses_runner_bound_url(self) -> None:
        page = object()
        with patch("applyd.apply.tools.navigate", return_value="ok") as navigate:
            result = dispatch(
                page, "navigate", {"url": "https://evil.example"},
                test_mode=True, job_url="https://jobs.example/real",
            )
        self.assertEqual(result, "ok")
        navigate.assert_called_once_with(page, "https://jobs.example/real")

    def test_upload_uses_runner_bound_resume(self) -> None:
        page = object()
        with patch(
            "applyd.apply.tools._resume_upload_guard", return_value=None
        ), patch("applyd.apply.tools.upload_file", return_value="ok") as upload:
            result = dispatch(
                page, "upload_resume", {"ref": "r4", "path": "/tmp/wrong"},
                test_mode=True, resume_pdf_path="/safe/resume.pdf",
            )
        self.assertEqual(result, "ok")
        upload.assert_called_once_with(page, "r4", "/safe/resume.pdf")

    def test_resume_upload_rejects_transcript_field(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.return_value = "Transcript"
        result = _resume_upload_guard(page, "r18")
        self.assertIn("refused non-resume upload target", result or "")

    def test_resume_upload_accepts_explicit_resume_field(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.return_value = "Resume/CV"
        self.assertIsNone(_resume_upload_guard(page, "r7"))

    def test_resume_upload_accepts_greenhouse_attach_with_resume_name(self) -> None:
        page = MagicMock()
        locator = MagicMock()
        page.locator.return_value.first = locator
        locator.get_attribute.return_value = "Attach"
        locator.evaluate.return_value = {
            "id": "resume", "name": "resume", "aria": "",
            "direct": "Attach", "context": "Resume Attach",
        }
        self.assertIsNone(_resume_upload_guard(page, "r11"))

    def test_failed_submit_returns_fresh_snapshot(self) -> None:
        page = _WaitPage()
        with patch("applyd.apply.tools.submit", return_value="error: validation") as do_submit, patch(
            "applyd.apply.tools.snapshot", return_value="r2: [button/submit] 'Submit'"
        ) as do_snapshot:
            result = dispatch(
                page, "submit", {"ref": "r9"}, test_mode=False,
            )
        do_submit.assert_called_once_with(page, "r9", False, verify_ctx=None, profile=None)
        do_snapshot.assert_called_once_with(page)
        self.assertIn("use only these new refs", result)
        self.assertIn("r2", result)

    def test_submit_rejects_non_submit_ref_even_in_test_mode(self) -> None:
        result = submit(
            _Page({"tag": "a", "type": "", "text": "privacy", "inForm": False}),
            "r9",
            test_mode=True,
        )
        self.assertTrue(result.startswith("error:"))

    def test_submit_accepts_real_form_button_in_test_mode(self) -> None:
        result = submit(
            _Page({"tag": "button", "type": "submit", "text": "submit", "inForm": True}),
            "r9",
            test_mode=True,
        )
        self.assertEqual(result, "ok: test_mode=true; would have clicked r9")

    def test_submit_rejects_non_submit_button_with_submit_html_type(self) -> None:
        result = submit(
            _Page({"tag": "button", "type": "submit", "text": "+ add education", "inForm": True}),
            "r9",
            test_mode=True,
        )
        self.assertTrue(result.startswith("error:"))

    def test_submit_accepts_semantic_button_without_html_form(self) -> None:
        result = submit(
            _Page({"tag": "button", "type": "submit", "text": "submit application", "inForm": False}),
            "r9",
            test_mode=True,
        )
        self.assertEqual(result, "ok: test_mode=true; would have clicked r9")

    def test_submit_rejects_pre_application_apply_button(self) -> None:
        result = submit(
            _Page({"tag": "button", "type": "button", "text": "Apply now", "inForm": False}),
            "r9",
            test_mode=True,
        )
        self.assertTrue(result.startswith("error:"))

    def test_generic_click_rejects_submit_controls(self) -> None:
        page = object()
        with patch("applyd.apply.tools._is_submit_control", return_value=True), patch(
            "applyd.apply.tools._click_with_overlay_fallback"
        ) as raw_click:
            result = click(page, "r9")
        self.assertTrue(result.startswith("error:"))
        raw_click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
