import unittest

from mmv.director_guard import (
    build_semantic_critic_messages,
    calm_score_for_planning,
    director_job_constraints,
    is_calm_direction,
    parse_semantic_critic_response,
    prompt_guard_problems,
    semantic_critic_verdict,
    strict_term_filter,
    strict_vocabulary,
)
from mmv.engine.analyze import ScoreMap, Section
from mmv.engine.backends import get_backend
from mmv.engine.plan import CHAOTIC, FRAGMENTATION, plan
from mmv.pipeline import load_vocabulary
from webapp.mondo_web import ProductionRequest, request_dict


class DirectorGuardTests(unittest.TestCase):
    def test_new_calm_words_and_camera_phrases(self):
        for word in ('soft', 'softly', 'hushed', 'hush', 'sleepy', 'drowsy', 'slumber', 'nap', 'unhurried',
                     'meditative', 'lull', 'lulling', 'cradle', 'restful', 'relaxing', 'still', 'placid'):
            with self.subTest(word=word):
                self.assertTrue(is_calm_direction({'direction': word}))
        self.assertFalse(is_calm_direction({'direction': 'Dreamy ambient footage'}))
        request = {'strict_director_mode': True, 'direction': 'A hushed walk'}
        self.assertTrue(prompt_guard_problems('The camera whips right with large amplitude at fast speed', request))
        self.assertTrue(prompt_guard_problems('The camera shakes slightly', request))
        self.assertTrue(prompt_guard_problems('The camera tracks the subject at fast speed', request))
        self.assertEqual(prompt_guard_problems('The dog shakes slightly and runs at fast speed', request), [])

    def test_explicit_custom_terms_filter_and_worked_example(self):
        request = {'strict_director_mode': True, 'direction': 'A hillside', 'custom_vocabulary': {
            'practical_effects': {'add': ['confetti', 'still fog', 'soot'], 'exclude': ['soot']},
        }}
        original = load_vocabulary()
        self.assertIs(strict_vocabulary(original, {}), original)
        self.assertIsNone(strict_term_filter({}))
        filtered = strict_vocabulary(original, request)
        self.assertIn('Practical confetti effects', filtered['practical_effects'])
        self.assertEqual(prompt_guard_problems('Practical confetti effects', request), [])
        self.assertNotIn('Practical soot effects', filtered['practical_effects'])
        self.assertFalse(is_calm_direction(request))
        for term in ('wet-flesh', 'convent laundry', 'forensic case footage', 'medical instructional footage'):
            self.assertTrue(prompt_guard_problems(term, request))
        self.assertTrue(any('illustrative only' in rule for rule in director_job_constraints(request)['rules']))

    def test_empty_filtered_pool_uses_original_and_plans(self):
        request = {'strict_director_mode': True, 'direction': 'A hillside'}
        vocab = {**load_vocabulary(), 'footage_anchors': ['Medical instructional footage']}
        with self.assertLogs('mmv.director_guard', 'WARNING') as logged:
            filtered = strict_vocabulary(vocab, request)
        self.assertEqual(len(logged.output), 1)
        self.assertIn('footage_anchors', logged.output[0])
        self.assertEqual(filtered['footage_anchors'], vocab['footage_anchors'])
        score = ScoreMap('song.wav', 144, 22050, 0, 4, sections=[Section(0, 144, 0, .2, 'low')])
        output = plan(score, width=1024, height=576, vocab=filtered, seed=1, backend=get_backend('local_h3'))
        self.assertEqual(output.segments[0].footage_anchor, 'Medical instructional footage')

    def test_director_job_constraints_opt_in(self):
        self.assertIsNone(director_job_constraints({"direction": "Calm bedtime lullaby", "strict_director_mode": False}))
        constraints = director_job_constraints(
            {"direction": "Gentle children's bedtime lullaby", "strict_director_mode": True},
            storyboard_ctx={"panels": [{"direction": "Owls watch from branches."}]},
        )
        self.assertIsNotNone(constraints)
        self.assertTrue(constraints["strict_mode"])
        self.assertTrue(constraints["calm_pacing_requested"])
        self.assertTrue(constraints["has_storyboard"])
        self.assertGreaterEqual(len(constraints["rules"]), 4)

    def test_calm_pacing_violation_and_override(self):
        req = {"direction": "Gentle children's bedtime lullaby", "strict_director_mode": True}
        bad = "Shot 1: camera shake and a whip pan into a chaotic montage across the nursery."
        problems = prompt_guard_problems(bad, req)
        self.assertEqual(len(problems), 3)
        self.assertTrue(any("camera shake" in p for p in problems))
        self.assertTrue(any("whip pan" in p for p in problems))
        self.assertTrue(any("chaotic montage" in p for p in problems))

        # Allowed if explicitly requested in user direction
        override_req = {"direction": "Calm verse followed by a whip pan transition", "strict_director_mode": True}
        override_problems = prompt_guard_problems("Shot 1: slow whip pan into the doorway.", override_req)
        self.assertEqual(override_problems, [])

    def test_unrequested_extraneous_effects_flagged_and_allowed_when_requested(self):
        req = {"direction": "Quiet moonlight zoo walk", "strict_director_mode": True}
        bad = "Shot 1: Confetti and soot fall beside cobwebs while medical archive footage flickers."
        problems = prompt_guard_problems(bad, req)
        self.assertGreaterEqual(len(problems), 4)
        self.assertTrue(any("confetti" in p for p in problems))
        self.assertTrue(any("soot" in p for p in problems))
        self.assertTrue(any("cobweb" in p for p in problems))
        self.assertTrue(any("medical archive footage" in p for p in problems))

        # Explicitly named in storyboard panel -> allowed
        allowed = prompt_guard_problems(
            "Shot 1: Dust and cobwebs cling to the attic beam.",
            req,
            storyboard_ctx={"panels": [{"direction": "Attic beam covered in cobwebs."}]},
        )
        self.assertEqual(allowed, [])

    def test_negative_directive_stay_awake(self):
        req = {"direction": "Nocturnal animals remain awake and patrol the zoo", "strict_director_mode": True}
        bad = "Shot 1: The owls are sleeping quietly on their branch."
        problems = prompt_guard_problems(bad, req)
        self.assertEqual(len(problems), 1)
        self.assertIn("sleeping", problems[0])

        # Negated phrasing ("not sleeping") must not trigger false positive
        ok = "Shot 1: The owls are not sleeping; they watch the pathway."
        self.assertEqual(prompt_guard_problems(ok, req), [])

    def test_child_safe_and_moderation_preflight_guard(self):
        default_req = {"direction": "Walk in a sunlit park", "content": {"nudity": "none", "sexual_content": "none"}}
        strict_req = {**default_req, "strict_director_mode": True}
        # Off by default: Mondo's own checks decide alone unless Strict Director mode is chosen.
        self.assertEqual(prompt_guard_problems("Shot 1: naked marble statues stand nearby.", default_req), [])
        self.assertEqual(prompt_guard_problems("Shot 1: she folds laundry and underwear.", default_req), [])
        self.assertTrue(any("naked" in p for p in prompt_guard_problems("Shot 1: naked marble statues stand nearby.", strict_req)))
        # Negated phrasing should not trigger
        self.assertEqual(prompt_guard_problems("Shot 1: calm park pathway, fully clothed, not naked.", strict_req), [])

        # Child/lullaby context also guards detailed anatomy
        lullaby_req = {"direction": "Children's bedtime lullaby", "content": {"nudity": "none", "sexual_content": "none"}}
        self.assertEqual(prompt_guard_problems("Shot 1: detailed anatomy of the sleeping child.", lullaby_req), [])
        self.assertTrue(any("detailed anatomy" in p for p in prompt_guard_problems(
            "Shot 1: detailed anatomy of the sleeping child.", {**lullaby_req, "strict_director_mode": True})))

    def test_request_dict_compatibility(self):
        default_req = request_dict(ProductionRequest())
        self.assertNotIn("strict_director_mode", default_req)
        self.assertNotIn("semantic_director_critic", default_req)
        strict_req = request_dict(ProductionRequest(strict_director_mode=True, semantic_director_critic=True))
        self.assertTrue(strict_req["strict_director_mode"])
        self.assertTrue(strict_req["semantic_director_critic"])

    def test_semantic_critic_message_builder_and_parser(self):
        sys_msg, user_msg = build_semantic_critic_messages(
            "Shot 1: A winged giraffe flies past Ada wearing Bo's raincoat.",
            {"direction": "Ada wears her yellow raincoat while watching calm zoo animals.", "strict_director_mode": True},
            storyboard_ctx={"panels": [{"panel": 1, "direction": "Giraffes graze quietly."}]},
            cast_digest="Ada wears a yellow raincoat.",
        )
        self.assertIn("strict JSON", sys_msg)
        self.assertIn("winged giraffe", user_msg)
        self.assertIn("Giraffes graze quietly.", user_msg)

        self.assertEqual(parse_semantic_critic_response('{"pass": true, "issues": []}'), [])
        self.assertEqual(parse_semantic_critic_response("not valid json"), [])
        self.assertEqual(parse_semantic_critic_response(""), [])
        self.assertEqual(semantic_critic_verdict("not valid json"), ([], True))
        self.assertEqual(semantic_critic_verdict('{"pass": true, "issues": []}'), ([], False))
        self.assertEqual(semantic_critic_verdict('{"pass": 1}'), ([], True))
        self.assertEqual(semantic_critic_verdict('{"pass": false, "issues": []}'), ([], True))

    def test_a_negated_term_in_the_brief_is_a_prohibition_not_a_request(self):
        req = {"direction": "Calm lullaby: no camera shake, no whip pans, no confetti.", "strict_director_mode": True}
        problems = prompt_guard_problems("Shot 1: camera shake, a whip pan and confetti fill the nursery.", req)
        self.assertTrue(any("camera shake" in p for p in problems))
        self.assertTrue(any("whip pan" in p for p in problems))
        self.assertTrue(any("confetti" in p for p in problems))

        fenced_fail = (
            "```json\n"
            '{"pass": false, "issues": ["Unrequested winged giraffe mutation", "Wardrobe swapped between Ada and Bo"]}\n'
            "```"
        )
        parsed = parse_semantic_critic_response(fenced_fail)
        self.assertEqual(len(parsed), 2)
        self.assertTrue(parsed[0].startswith("Semantic director critic:"))
        self.assertIn("winged giraffe", parsed[0])
        self.assertIn("Wardrobe swapped", parsed[1])

    def test_calm_score_for_planning_strict_vs_default_and_plan_output(self):
        score = ScoreMap(
            source="lullaby.wav",
            duration_frames=480,
            sample_rate=22050,
            tempo_bpm=80.0,
            beats_per_bar=4,
            beat_frames=[0, 24, 48, 72, 96, 120, 144, 168, 192, 216, 240, 264, 288, 312, 336, 360, 384, 408, 432, 456],
            downbeat_frames=[0, 96, 192, 288, 384],
            beat_energy=[0.9] * 20,
            sections=[
                Section(0, 240, 0, 0.85, "high"),
                Section(240, 480, 1, 0.95, "peak"),
            ],
        )
        # Unchanged without strict_director_mode or without calm direction
        self.assertIs(calm_score_for_planning(score, {"direction": "Gentle bedtime lullaby", "strict_director_mode": False}), score)
        self.assertIs(calm_score_for_planning(score, {"direction": "High energy strobe party", "strict_director_mode": True}), score)

        # Strict + calm direction caps labels and energies
        calm = calm_score_for_planning(score, {"direction": "Gentle bedtime lullaby", "strict_director_mode": True, "ref_policy": "all"})
        self.assertEqual([s.label for s in calm.sections], ["low", "mid"])
        self.assertTrue(all(s.energy <= 0.35 for s in calm.sections))
        self.assertTrue(all(e <= 0.35 for e in calm.beat_energy))

        # Original score remains untouched
        self.assertEqual([s.label for s in score.sections], ["high", "peak"])

        # Preserves peak when ref_policy == fragmentation
        frag = calm_score_for_planning(score, {"direction": "Gentle bedtime lullaby", "strict_director_mode": True, "ref_policy": "fragmentation"})
        self.assertEqual([s.label for s in frag.sections], ["mid", "peak"])

        # Planned ShotPlan under capped score contains zero CHAOTIC segments
        planned = plan(calm, width=1280, height=720, vocab=load_vocabulary("full"), seed=1, slug="calm",
                       bars_per_phrase=2, ref_policy="all", cast_size=1, on_screen=1, ensemble_mode="off",
                       backend=get_backend("local_h3"))
        self.assertTrue(planned.segments)
        self.assertFalse(any(seg.montage_type == CHAOTIC for seg in planned.segments))
        self.assertFalse(any(seg.montage_type == FRAGMENTATION for seg in planned.segments))


if __name__ == "__main__":
    unittest.main()
