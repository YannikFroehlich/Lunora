import base64
import io
import json
from unittest import mock
from urllib.error import HTTPError

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import ExifTags, Image

from app.models import AiChatTurn, AiProviderConnection
from app.services import ai_chat, ai_speech
from app.services.ai_providers import encrypt_token
from app.tests.helpers import FakeJsonResponse
from app.tests.test_ai_chat import AI, says

WEBM = b"\x1a\x45\xdf\xa3" + b"sound" * 100


def picture(size=(3000, 1500), kind="JPEG", name="foto.jpg"):
    image = Image.new("RGB", size, "red")
    exif = Image.Exif()
    exif[ExifTags.Base.Artist] = "Geheimer Ort"
    output = io.BytesIO()
    image.save(output, kind, exif=exif)
    return SimpleUploadedFile(name, output.getvalue(), content_type="image/jpeg")


def recording(data=WEBM, name="aufnahme.webm"):
    return SimpleUploadedFile(name, data, content_type="audio/webm")


@override_settings(**AI)
class AiChatMediaTests(TestCase):
    """LUNORA-189: pictures and speech input in the AI chat."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("ada", "ada@example.com", "pw-123456789")
        self.client.force_login(self.user)
        self.chat_request = self.patch("app.services.ai_chat.urlopen")
        self.speech_request = self.patch("app.services.ai_speech.urlopen")

    def patch(self, target):
        patcher = mock.patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def connect(self, provider):
        AiProviderConnection.objects.create(
            user=self.user,
            provider=provider,
            model="own-model",
            api_key_encrypted=encrypt_token("my-own-key"),
        )

    def send(self, text, *images, answer=None, **data):
        self.chat_request.side_effect = [answer or says("Ok", prompt_tokens=1000, completion_tokens=100)]
        return self.client.post("/assistant/send/", {"message": text, "images": images, **data})

    def payload(self):
        return json.loads(self.chat_request.call_args.args[0].data)

    def speak(self, upload=None):
        return self.client.post("/assistant/transcribe/", {"audio": upload or recording()})

    # ---- Pictures

    def test_picture_reaches_a_vision_model_without_metadata(self):
        self.assertTrue(self.send("Was ist das?", picture()).json()["ok"])
        payload = self.payload()
        self.assertEqual(payload["model"], "@cf/google/gemma-4-26b-a4b-it")
        text, image = payload["messages"][-1]["content"]
        self.assertEqual(text, {"type": "text", "text": "Was ist das?"})
        prefix, data = image["image_url"]["url"].split(",")
        self.assertEqual(prefix, "data:image/jpeg;base64")
        data = base64.b64decode(data)
        self.assertNotIn(b"Geheimer Ort", data)
        with Image.open(io.BytesIO(data)) as sent:
            self.assertEqual(sent.size, (1568, 784))
        # 1000 tokens in and 100 out at the vision model's prices.
        self.assertEqual(cache.get(ai_chat._neuron_key()), 12)

    def test_only_the_latest_pictures_stay_for_follow_ups(self):
        chat = self.send("", picture((50, 40))).json()["chat"]
        self.assertContains(self.client.get("/assistant/"), 'src="data:image/jpeg;base64,')
        self.send("Und sonst?", chat=chat)
        self.assertEqual(len(ai_chat._images_in(self.payload()["messages"])), 1)
        self.send("Und das?", picture((60, 40)), chat=chat)
        messages = self.payload()["messages"]
        self.assertEqual(len(ai_chat._images_in(messages)), 1)
        self.assertIn("nicht mehr vorliegt", messages[1]["content"])
        self.assertContains(self.client.get("/assistant/"), "1 Bild")
        self.send("Neu")
        self.assertEqual(self.payload()["model"], "@cf/zai-org/glm-4.7-flash")

    def test_bad_pictures_are_refused(self):
        broken = SimpleUploadedFile("a.jpg", b"no picture", content_type="image/jpeg")
        for images, text in (
            ([broken], "nicht gelesen"),
            ([picture((5, 5), "GIF", "a.gif")], "nicht gelesen"),
            ([picture((5, 5)) for _ in range(4)], "Mehr als 3"),
        ):
            with self.subTest(text=text):
                response = self.send("Hallo", *images)
                self.assertEqual(response.status_code, 400)
                self.assertIn(text, response.json()["error"])
        with mock.patch.object(ai_chat, "IMAGE_MAX_BYTES", 10):
            self.assertIn("höchstens", self.send("Hallo", picture((5, 5))).json()["error"])
        self.chat_request.assert_not_called()

    def test_own_model_without_eyes_is_explained(self):
        self.connect("mistral")
        for code, body, text in (
            (400, b"no image support", "keine Bilder lesen"),
            (404, b"", "keine Bilder lesen"),
            (400, b"API key not valid", "nimmt deinen API-Key nicht an"),
            (401, b"", "nimmt deinen API-Key nicht an"),
        ):
            with self.subTest(code=code, body=body):
                error = HTTPError("url", code, "No", {}, io.BytesIO(body))
                self.assertIn(text, self.send("Hallo", picture((5, 5)), answer=error).json()["error"])
        self.assertEqual(self.payload()["model"], "own-model")
        self.assertFalse(AiChatTurn.objects.exclude(answer="").exists())

    # ---- Speech

    def test_shared_speech_input(self):
        self.speech_request.return_value = FakeJsonResponse(
            {"result": {"text": " Setz Milch auf den Zettel. "}}
        )
        data = self.speak().json()
        self.assertEqual((data["ok"], data["text"]), (True, "Setz Milch auf den Zettel."))
        self.assertIn("% Kontingent", data["quota"])
        request = self.speech_request.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/accounts/acc/ai/run/@cf/openai/whisper-large-v3-turbo"))
        self.assertEqual(base64.b64decode(json.loads(request.data)["audio"]), WEBM)
        self.assertGreater(cache.get(ai_chat._neuron_key()), 0)
        self.chat_request.assert_not_called()
        self.assertContains(self.client.get("/assistant/"), "Spracheingabe (über Cloudflare)")

    @override_settings(CLOUDFLARE_AI_CHAT_DAILY_NEURONS=0)
    def test_own_provider_writes_down_without_the_shared_limit(self):
        self.assertIn("aufgebraucht", self.speak().json()["error"])
        self.connect("groq")
        self.speech_request.return_value = FakeJsonResponse({"text": "Hallo"})
        self.assertEqual(self.speak().json()["text"], "Hallo")
        request = self.speech_request.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.groq.com/openai/v1/audio/transcriptions")
        self.assertEqual(request.get_header("Authorization"), "Bearer my-own-key")
        self.assertIn(b'name="model"\r\n\r\nwhisper-large-v3-turbo\r\n', request.data)
        self.assertIn(b"Content-Type: audio/webm\r\n\r\n" + WEBM + b"\r\n--", request.data)

    def test_provider_without_transcription_uses_cloudflare_or_hides_the_button(self):
        self.connect("gemini")
        self.assertEqual(ai_speech.provider_label(self.user), "Cloudflare")
        with override_settings(CLOUDFLARE_AI_API_TOKEN=""):
            self.assertNotContains(self.client.get("/assistant/"), "data-ai-chat-voice")
            self.assertEqual(self.speak().status_code, 400)
        self.speech_request.assert_not_called()

    def test_bad_recordings_and_errors(self):
        for upload in (recording(b"no sound"), recording(name="a.exe"), None):
            data = {"audio": upload} if upload else {}
            self.assertEqual(self.client.post("/assistant/transcribe/", data).status_code, 400)
        self.speech_request.assert_not_called()
        for answer, text in (
            (FakeJsonResponse({"result": {"text": ""}}), "nichts verstanden"),
            (HTTPError("url", 429, "No", {}, io.BytesIO()), "aufgebraucht"),
            (TimeoutError(), "nicht verfügbar"),
        ):
            self.speech_request.side_effect = [answer]
            self.assertIn(text, self.speak().json()["error"])
        self.client.logout()
        self.assertEqual(self.speak().status_code, 302)
