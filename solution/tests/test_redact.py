import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import redact  # noqa: E402

R = redact.REDACTED


class RedactText(unittest.TestCase):
    def test_known_tokens(self):
        cases = [
            "key sk-ant-api03-" + "a" * 40 + " here",
            "ghp_" + "A" * 36,
            "github_pat_" + "x" * 40,
            "AK" + "IAABCDEFGHIJKLMNOP",
            "xox" + "b-123456789012-abcdefghij",
            "AIza" + "B" * 35,
            "sk_live_" + "c" * 24,
            "Authorization: Bea" + "rer abcdefghijklmnopqrstuvwxyz0123",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        ]
        for c in cases:
            out = redact.redact_text(c)
            self.assertIn(R, out, c)
            self.assertTrue(redact.contains_secret(c), c)

    def test_private_key_block(self):
        begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
        text = begin + "\nMIIE...\n-----END RSA PRIVATE KEY-----\nafter"
        self.assertEqual(redact.redact_text(text), R + "\nafter")

    def test_url_credentials(self):
        out = redact.redact_text("the db is at postgres:" + "//admin:s3cretPass@db.example.com:5432/app")
        self.assertNotIn("s3cretPass", out)
        self.assertIn("db.example.com", out)
        # a secret-named key loses its whole value
        out = redact.redact_text("DATABASE_URL=postgres:" + "//admin:s3cretPass@db.example.com:5432/app")
        self.assertEqual(out, "DATABASE_URL=" + R)

    def test_bypass_shapes(self):
        # userinfo without a colon, quoted values with spaces/commas, short values
        out = redact.redact_text("see https:" + "//tok3nOnly@api.example.com/x")
        self.assertNotIn("tok3nOnly", out)
        self.assertIn("api.example.com", out)
        out = redact.redact_text('api_key: "ab, cd; ef"')
        self.assertEqual(out, 'api_key: "' + R + '"')
        out = redact.redact_text("SECRET_TOKEN=ab,cd;ef")
        self.assertEqual(out, "SECRET_TOKEN=" + R)
        self.assertEqual(redact.redact_text("password=ab"), "password=" + R)

    def test_env_style_assignments(self):
        for line in ["API_KEY=abcd1234efgh", "export STRIPE_SECRET = 'whsec_1234abcd'",
                     'password: "hunter22"', '"accessToken": "zzzz-1111"', "DB_PASSWORD=p@ss"]:
            out = redact.redact_text(line)
            self.assertIn(R, out, line)
        # the key name survives, so the reader knows what was there
        self.assertTrue(redact.redact_text("API_KEY=abcd1234efgh").startswith("API_KEY="))

    def test_high_entropy_blob(self):
        blob = "x" * 10 + "Qm9Zv2Lk8P1aB3cD4eF5gH6iJ7kL8mN9oP0qR1sT2uV3wX4yZ5a6b7c8d9e0f"
        self.assertIn(R, redact.redact_text("token is " + blob))

    def test_keeps_ordinary_text(self):
        keep = [
            "Use pnpm, never npm, because the lockfile is pnpm's.",
            "Run `pnpm prisma migrate dev` before `pnpm test`; see src/users/use-cases/create-user.use-case.ts",
            "NODE_ENV=production is set in CI",
            "commit 3f786850e387550fdab836ed7e6dc881de23001b fixed it",
            "the-very-long-kebab-case-component-name-that-goes-on-and-on-forever",
            "https://github.com/gabrielvrl/never-say-it-twice/blob/main/README.md",
        ]
        for k in keep:
            self.assertEqual(redact.redact_text(k), k)

    def test_obj_recursion(self):
        obj = {"a": ["ghp_" + "A" * 36], "b": {"c": "fine"}, "n": 3}
        out = redact.redact_obj(obj)
        self.assertEqual(out["a"][0], R)
        self.assertEqual(out["b"]["c"], "fine")
        self.assertEqual(out["n"], 3)

    def test_env_dump_and_files(self):
        self.assertTrue(redact.looks_like_env_dump("FOO=1\nBAR=2\n"))
        self.assertFalse(redact.looks_like_env_dump("FOO=1 is the default"))
        for p in [".env", ".env.local", "config/.env.production", "id_rsa", "x/credentials.json",
                  "server.pem", ".npmrc", "secrets.yaml"]:
            self.assertTrue(redact.is_secret_file(p), p)
        for p in [".env.example", "src/env.ts", "README.md", "pem-parser.ts"]:
            self.assertFalse(redact.is_secret_file(p), p)


if __name__ == "__main__":
    unittest.main()
