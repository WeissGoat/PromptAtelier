import unittest

from tags_machine_core.clients.novelai import NovelAIClient
from tags_machine_core.composers import ScriptComposer
from tags_machine_core.execution import split_novelai_samples
from tags_machine_core.renderers import NovelAIRenderAdapter


class NovelAIValidationTest(unittest.TestCase):
    def setUp(self):
        self.bundle = ScriptComposer().compose_full_prompt(prompt="akemi homura, standing")
        self.adapter = NovelAIRenderAdapter()

    def test_explicit_negative_seed_is_rejected(self):
        with self.assertRaisesRegex(
            ValueError,
            "NovelAI parameter seed must be between 0 and 18446744073709551615, got -1",
        ):
            self.adapter.build_request(self.bundle, seed=-1)

    def test_params_negative_seed_is_rejected(self):
        with self.assertRaisesRegex(
            ValueError,
            "NovelAI parameter seed must be between 0 and 18446744073709551615, got -1",
        ):
            self.adapter.build_request(self.bundle, params={"seed": -1})

    def test_params_seed_is_validated_even_when_explicit_seed_exists(self):
        with self.assertRaisesRegex(
            ValueError,
            "NovelAI parameter seed must be between 0 and 18446744073709551615, got -1",
        ):
            self.adapter.build_request(self.bundle, seed=123, params={"seed": -1})

    def test_n_samples_above_single_request_limit_is_kept_for_batch_split(self):
        request = self.adapter.build_request(
            self.bundle,
            width=1024,
            height=1024,
            params={"n_samples": 20},
        )

        self.assertEqual(request.params["n_samples"], 20)

    def test_zero_n_samples_is_rejected(self):
        with self.assertRaisesRegex(
            ValueError,
            "NovelAI parameter n_samples must be at least 1, got 0",
        ):
            self.adapter.build_request(
                self.bundle,
                width=1024,
                height=1024,
                params={"n_samples": 0},
            )

    def test_fractional_integer_parameter_is_rejected(self):
        with self.assertRaisesRegex(
            ValueError,
            "NovelAI parameter steps must be between 1 and 50, got 3.5",
        ):
            self.adapter.build_request(self.bundle, params={"steps": 3.5})

    def test_omitted_seed_still_generates_valid_seed(self):
        request = self.adapter.build_request(self.bundle)

        self.assertGreaterEqual(request.params["seed"], 0)
        self.assertLessEqual(request.params["seed"], 4294967295)
        self.assertEqual(request.params["extra_noise_seed"], request.params["seed"])

    def test_valid_seed_is_preserved(self):
        request = self.adapter.build_request(self.bundle, seed=123)

        self.assertEqual(request.seed, 123)
        self.assertEqual(request.params["seed"], 123)
        self.assertEqual(request.params["extra_noise_seed"], 123)

    def test_v5_payload_preserves_uint64_and_independent_noise_seed(self):
        for model in ("nai-diffusion-5-full", "nai-diffusion-5-curated"):
            with self.subTest(model=model):
                request = self.adapter.build_request(
                    self.bundle, model=model,
                    params={"seed": "6193685524", "extra_noise_seed": 2**64 - 1, "n_samples": 2},
                )
                self.assertEqual(request.seed, 6_193_685_524)
                client = NovelAIClient(access_token="mock")
                for i, sample in enumerate(split_novelai_samples(request)):
                    params = client.build_payload(sample)["parameters"]
                    self.assertEqual(params["seed"], 6_193_685_524 + i)
                    self.assertEqual(params["extra_noise_seed"], 2**64 - 1)

    def test_sample_split_increments_default_noise_seed_past_32_bits(self):
        request = self.adapter.build_request(
            self.bundle, model="nai-diffusion-5-full", seed=2**32 - 1, params={"n_samples": 2},
        )
        samples = split_novelai_samples(request)
        for i, sample in enumerate(samples):
            self.assertEqual(sample.seed, 2**32 - 1 + i)
            self.assertEqual(sample.params["seed"], sample.seed)
            self.assertEqual(sample.params["extra_noise_seed"], sample.seed)

    def test_invalid_seeds_and_uint64_overflow_are_rejected(self):
        for key in ("seed", "extra_noise_seed"):
            for value in (True, 5.5, 2**64, -1):
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    self.adapter.build_request(self.bundle, params={key: value})
        request = self.adapter.build_request(self.bundle, seed=2**64 - 1, params={"n_samples": 2})
        with self.assertRaisesRegex(ValueError, "seed"):
            split_novelai_samples(request)


if __name__ == "__main__":
    unittest.main()
