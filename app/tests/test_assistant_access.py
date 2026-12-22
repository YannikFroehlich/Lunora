import base64
import io
import json
import random
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from app.models import (
    AssistantClient,
    AuditLogEntry,
    Profile,
    ShoppingItem,
    ShoppingListShare,
    SystemSettings,
    Task,
    TaskLabel,
    TaskList,
    TaskShare,
    TicketAttachment,
    TrashedItem,
    WishList,
    WishListItem,
    WishListReservation,
    WishListShare,
)
from app.services import oidc_backchannel
from app.services.assistant_access import TOOL_TITLES

ISSUER = "https://auth.example.test/realms/yfserver"
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
MCP_SETTINGS = {
    "OIDC_ISSUER": ISSUER,
    "OIDC_CLIENT_ID": "lunora",
    "OIDC_CLIENT_SECRET": "client-secret",
    "OIDC_REQUIRED_GROUP": "",
    "LUNORA_MCP_CLIENT_IDS": ["lunora-mcp"],
}


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def access_token(key=SIGNING_KEY, **overrides):
    claims = {
        "iss": ISSUER,
        "typ": "Bearer",
        "azp": "lunora-mcp",
        "aud": "account",
        "exp": time.time() + 300,
        "iat": time.time(),
        "sub": "kc-user-1",
    }
    claims.update(overrides)
    claims = {name: value for name, value in claims.items() if value is not None}
    head = b64url(json.dumps({"alg": "RS256", "kid": "k1", "typ": "JWT"}).encode())
    body = b64url(json.dumps(claims).encode())
    signature = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64url(signature)}"


@override_settings(**MCP_SETTINGS)
class AssistantAccessTests(TestCase):
    def setUp(self):
        oidc_backchannel._jwks_cache[ISSUER] = (time.time(), {"k1": SIGNING_KEY.public_key()})
        self.addCleanup(oidc_backchannel._jwks_cache.pop, ISSUER, None)
        self.addCleanup(cache.clear)
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": True})
        self.user = get_user_model().objects.create_user(username="ada", password="pw-12345!")
        Profile.objects.create(user=self.user, display_name="Ada", oidc_subject="kc-user-1")

    def rpc(self, method, params=None, *, token=None, message_id=1):
        message = {"jsonrpc": "2.0", "method": method}
        if message_id is not None:
            message["id"] = message_id
        if params is not None:
            message["params"] = params
        return self.client.post(
            "/mcp/",
            data=json.dumps(message),
            content_type="application/json",
            headers={"Authorization": f"Bearer {token or access_token()}"},
        )

    def call(self, name, arguments, **kwargs):
        response = self.rpc("tools/call", {"name": name, "arguments": arguments}, **kwargs)
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        return result["content"][0]["text"], result["isError"]

    def test_metadata_points_assistants_to_keycloak(self):
        for path in (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
            "/.well-known/oauth-protected-resource/mcp/",
        ):
            data = self.client.get(path).json()
            self.assertEqual(data["resource"], "http://testserver/mcp")
            self.assertEqual(data["authorization_servers"], [ISSUER])
            # Only scopes the Keycloak client has: otherwise Claude asks for all and Keycloak refuses.
            self.assertEqual(data["scopes_supported"], ["openid"])

    def test_request_without_token_is_sent_to_the_metadata(self):
        # Claude drops the trailing slash of the address it was given; both spellings must answer.
        for path in ("/mcp", "/mcp/"):
            response = self.client.post(path, data="{}", content_type="application/json")
            self.assertEqual(response.status_code, 401)
            self.assertIn(
                'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"',
                response["WWW-Authenticate"],
            )
            self.assertIn('scope="openid"', response["WWW-Authenticate"])

    def test_address_without_trailing_slash_serves_tools(self):
        response = self.client.post(
            "/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {access_token()}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("shopping_list_add", [tool["name"] for tool in response.json()["result"]["tools"]])

    def test_tokens_that_are_not_good_enough_are_refused(self):
        foreign_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        bad_tokens = {
            "other signing key": access_token(key=foreign_key),
            "other client": access_token(azp="some-other-app"),
            "expired": access_token(exp=time.time() - 3600),
            "other issuer": access_token(iss="https://evil.example.test/realms/yfserver"),
            "id token": access_token(typ="ID"),
            "garbage": "not-a-jwt",
        }
        for label, token in bad_tokens.items():
            with self.subTest(label):
                response = self.rpc("tools/list", token=token)
                self.assertEqual(response.status_code, 401)
                self.assertIn('error="invalid_token"', response["WWW-Authenticate"])

    def test_unlinked_or_inactive_accounts_are_refused(self):
        response = self.rpc("tools/list", token=access_token(sub="kc-someone-else"))
        self.assertEqual(response.status_code, 403)
        self.assertIn("Mit yfserver-Konto anmelden", response.json()["error"])
        self.assertFalse(get_user_model().objects.filter(username="kc-someone-else").exists())
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.rpc("tools/list").status_code, 403)

    @override_settings(OIDC_REQUIRED_GROUP="dev-access")
    def test_required_group_comes_from_the_token(self):
        self.assertEqual(self.rpc("tools/list").status_code, 403)
        self.assertEqual(self.rpc("tools/list", token=access_token(groups=["dev-access"])).status_code, 200)

    def test_switch_off_or_unconfigured_closes_the_endpoint(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": False})
        self.assertEqual(self.rpc("tools/list").status_code, 503)
        with override_settings(LUNORA_MCP_CLIENT_IDS=[]):
            self.assertEqual(self.rpc("tools/list").status_code, 404)
            self.assertEqual(self.client.get("/.well-known/oauth-protected-resource").status_code, 404)

    def test_switch_is_off_until_an_admin_turns_it_on(self):
        SystemSettings.objects.all().delete()
        self.assertEqual(self.rpc("tools/list").status_code, 503)

    def test_handshake_and_tool_list(self):
        response = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        result = response.json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(self.rpc("notifications/initialized", message_id=None).status_code, 202)
        tools = self.rpc("tools/list").json()["result"]["tools"]
        self.assertEqual(
            [tool["name"] for tool in tools],
            ["shopping_list_get", "shopping_list_add", "shopping_list_check"],
        )
        self.assertEqual(self.rpc("resources/list").json()["error"]["code"], -32601)
        self.assertEqual(self.client.get("/mcp/", headers={"Authorization": "Bearer x"}).status_code, 405)

    def test_a_switched_off_tool_disappears_for_assistants(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"disabled_tools": ["shopping"]})
        self.assertEqual(self.rpc("tools/list").json()["result"]["tools"], [])

    def test_unknown_protocol_version_gets_the_newest(self):
        result = self.rpc("initialize", {"protocolVersion": "1999-01-01"}).json()["result"]
        self.assertEqual(result["protocolVersion"], "2025-11-25")

    def test_add_puts_items_on_the_list_without_doubles(self):
        ShoppingItem.objects.create(owner=self.user, name="Milch", is_done=True)
        text, is_error = self.call(
            "shopping_list_add",
            {"items": [{"name": "Eier", "quantity": "6 Stück"}, {"name": "milch"}, {"name": "  "}]},
        )
        self.assertFalse(is_error)
        self.assertIn("Auf deinen Einkaufszettel gesetzt: Eier (6 Stück), milch", text)
        self.assertEqual(
            sorted(ShoppingItem.objects.filter(owner=self.user).values_list("name", "quantity", "is_done")),
            [("Eier", "6 Stück", False), ("Milch", "", False)],
        )

    def test_get_shows_the_list_by_aisle_and_shared_lists(self):
        ShoppingItem.objects.create(owner=self.user, name="Zwiebeln", quantity="3")
        ShoppingItem.objects.create(owner=self.user, name="Milch", is_done=True)
        friend = get_user_model().objects.create_user(username="grace", password="pw-12345!")
        Profile.objects.create(user=friend, display_name="Grace")
        ShoppingListShare.objects.create(owner=friend, user=self.user)
        ShoppingItem.objects.create(owner=friend, name="Kaffee")
        text, is_error = self.call("shopping_list_get", {})
        self.assertFalse(is_error)
        self.assertIn("Obst & Gemüse: Zwiebeln (3)", text)
        self.assertIn("Im Wagen (abgehakt): Milch", text)
        self.assertIn(f"list_id {friend.pk}: Einkaufszettel von Grace", text)
        self.assertNotIn("Kaffee", text)
        text, _is_error = self.call("shopping_list_get", {"list_id": friend.pk})
        self.assertIn("Kaffee", text)

    def test_lists_that_are_not_shared_stay_closed(self):
        stranger = get_user_model().objects.create_user(username="mallory", password="pw-12345!")
        ShoppingItem.objects.create(owner=stranger, name="Geheim")
        for name, arguments in (
            ("shopping_list_get", {"list_id": stranger.pk}),
            ("shopping_list_add", {"items": [{"name": "Brot"}], "list_id": stranger.pk}),
            ("shopping_list_check", {"names": ["Geheim"], "list_id": stranger.pk}),
        ):
            with self.subTest(name):
                text, is_error = self.call(name, arguments)
                self.assertTrue(is_error)
                self.assertNotIn("Geheim", text)
        self.assertEqual(ShoppingItem.objects.filter(owner=stranger).count(), 1)

    def test_check_ticks_items_by_name(self):
        ShoppingItem.objects.create(owner=self.user, name="Hafermilch")
        ShoppingItem.objects.create(owner=self.user, name="Brot")
        ShoppingItem.objects.create(owner=self.user, name="Brötchen")
        text, is_error = self.call("shopping_list_check", {"names": ["milch", "Brot", "Käse"]})
        self.assertFalse(is_error)
        self.assertIn("Abgehakt: Hafermilch, Brot", text)
        self.assertIn("Nicht eindeutig gefunden: Käse", text)
        self.assertEqual(
            sorted(ShoppingItem.objects.filter(owner=self.user, is_done=True).values_list("name", flat=True)),
            ["Brot", "Hafermilch"],
        )
        self.call("shopping_list_check", {"names": ["Brot"], "done": False})
        self.assertFalse(ShoppingItem.objects.get(name="Brot").is_done)

    def test_bad_arguments_and_disabled_tools_are_tool_errors(self):
        _text, is_error = self.call("shopping_list_add", {"items": "Milch"})
        self.assertTrue(is_error)
        self.assertEqual(
            self.rpc("tools/call", {"name": "delete_everything"}).json()["error"]["code"], -32602
        )
        SystemSettings.objects.update_or_create(pk=1, defaults={"tools_enabled": False})
        text, is_error = self.call("shopping_list_add", {"items": [{"name": "Milch"}]})
        self.assertTrue(is_error)
        self.assertFalse(ShoppingItem.objects.exists())

    def test_malformed_bodies(self):
        headers = {"Authorization": f"Bearer {access_token()}"}
        response = self.client.post("/mcp/", data="{", content_type="application/json", headers=headers)
        self.assertEqual(response.json()["error"]["code"], -32700)
        response = self.client.post("/mcp/", data="[]", content_type="application/json", headers=headers)
        self.assertEqual(response.json()["error"]["code"], -32600)

    def test_calls_are_throttled_per_user(self):
        for _ in range(60):
            self.rpc("ping")
        self.assertEqual(self.rpc("ping").status_code, 429)


@override_settings(**MCP_SETTINGS)
class AssistantPermissionTests(TestCase):
    def setUp(self):
        oidc_backchannel._jwks_cache[ISSUER] = (time.time(), {"k1": SIGNING_KEY.public_key()})
        self.addCleanup(oidc_backchannel._jwks_cache.pop, ISSUER, None)
        self.addCleanup(cache.clear)
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": True})
        self.user = get_user_model().objects.create_user(username="ada", password="pw-12345!")
        self.profile = Profile.objects.create(user=self.user, display_name="Ada", oidc_subject="kc-user-1")

    def rpc(self, method, params=None):
        return self.client.post(
            "/mcp/",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {access_token()}"},
        ).json()["result"]

    def tool_names(self):
        return [tool["name"] for tool in self.rpc("tools/list")["tools"]]

    def set_shopping(self, level):
        self.profile.assistant_permissions = {"shopping": level}
        self.profile.save()

    def test_every_tool_names_its_area_and_level(self):
        from app.services.assistant_access import TOOL_ACCESS, TOOL_HANDLERS, TOOLS
        from app.services.assistant_permissions import AREAS

        self.assertEqual({tool["name"] for tool in TOOLS}, set(TOOL_HANDLERS))
        self.assertEqual(set(TOOL_ACCESS), set(TOOL_HANDLERS))
        self.assertTrue({area for area, _level in TOOL_ACCESS.values()} <= set(AREAS))

    def test_shopping_list_is_open_by_default(self):
        self.assertEqual(self.tool_names(), ["shopping_list_get", "shopping_list_add", "shopping_list_check"])

    def test_read_only_hides_and_refuses_the_changing_tools(self):
        self.set_shopping("read")
        self.assertEqual(self.tool_names(), ["shopping_list_get"])
        result = self.rpc(
            "tools/call", {"name": "shopping_list_add", "arguments": {"items": [{"name": "Milch"}]}}
        )
        self.assertTrue(result["isError"])
        self.assertIn("Einstellungen → Sicherheit → KI-Assistenten", result["content"][0]["text"])
        self.assertFalse(ShoppingItem.objects.exists())

    def test_no_access_hides_the_area(self):
        self.set_shopping("none")
        self.assertEqual(self.tool_names(), [])
        self.assertTrue(self.rpc("tools/call", {"name": "shopping_list_get", "arguments": {}})["isError"])

    def test_disabled_area_disappears_from_the_list(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"tools_enabled": False})
        self.assertEqual(self.tool_names(), [])

    def test_unknown_or_broken_stored_values_fall_back_to_the_default(self):
        from app.services.assistant_permissions import area_levels

        defaults = {
            "shopping": "write",
            "wishlist": "none",
            "tasks": "none",
            "docs": "none",
        }
        self.profile.assistant_permissions = {"shopping": "admin", "nuclear": "write"}
        self.assertEqual(area_levels(self.profile), defaults)
        self.profile.assistant_permissions = ["shopping"]
        self.assertEqual(area_levels(self.profile), defaults)

    def test_settings_page_changes_the_levels(self):
        self.client.force_login(self.user)
        response = self.client.get("/settings/")
        self.assertContains(response, 'id="settings-panel-assistants"')
        self.assertContains(response, "http://testserver/mcp<")
        response = self.client.post(
            "/settings/",
            {
                "form_name": "assistant_permissions",
                "shopping": "read",
                "wishlist": "write",
                "tasks": "read",
                "docs": "write",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.profile.refresh_from_db()
        saved = {
            "shopping": "read",
            "wishlist": "write",
            "tasks": "read",
            "docs": "write",
        }
        self.assertEqual(self.profile.assistant_permissions, saved)
        self.client.post(
            "/settings/",
            {
                "form_name": "assistant_permissions",
                "shopping": "everything",
                "wishlist": "none",
                "tasks": "none",
                "docs": "none",
            },
        )
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assistant_permissions, saved)

    def test_calendar_notes_and_weather_are_not_offered_to_assistants(self):
        from app.services.assistant_access import TOOL_ACCESS
        from app.services.assistant_permissions import AREAS, area_levels

        gone = {"calendar", "notes", "weather"}
        self.assertFalse(gone & set(AREAS))
        self.assertFalse(gone & {area for area, _level in TOOL_ACCESS.values()})
        self.profile.assistant_permissions = {"shopping": "write", "calendar": "write", "notes": "write"}
        self.assertEqual(set(area_levels(self.profile)), {"shopping", "wishlist", "tasks", "docs"})
        self.client.force_login(self.user)
        form = self.client.get("/settings/").context["assistant_form"]
        self.assertEqual(set(form.fields), {"shopping", "wishlist", "tasks", "docs"})
        self.assertNotIn("calendar_events_get", self.tool_names())
        response = self.client.post(
            "/mcp",
            data=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "weather_get", "arguments": {}},
                }
            ),
            content_type="application/json",
            headers={"Authorization": f"Bearer {access_token()}"},
        )
        self.assertIn("error", response.json())

    def test_settings_section_only_while_assistants_can_connect(self):
        self.client.force_login(self.user)
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": False})
        response = self.client.get("/settings/")
        self.assertNotContains(response, 'id="settings-panel-assistants"')
        self.assertNotContains(response, "settings-panel-assistants")
        self.client.post("/settings/", {"form_name": "assistant_permissions", "shopping": "none"})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assistant_permissions, {})
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": True})
        with self.settings(LUNORA_MCP_CLIENT_IDS=[]):
            self.assertNotContains(self.client.get("/settings/"), "settings-panel-assistants")


@override_settings(**MCP_SETTINGS)
class AssistantWishListTests(TestCase):
    def setUp(self):
        oidc_backchannel._jwks_cache[ISSUER] = (time.time(), {"k1": SIGNING_KEY.public_key()})
        self.addCleanup(oidc_backchannel._jwks_cache.pop, ISSUER, None)
        self.addCleanup(cache.clear)
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": True})
        self.user = get_user_model().objects.create_user(username="ada", password="pw-12345!")
        self.profile = Profile.objects.create(
            user=self.user,
            display_name="Ada",
            oidc_subject="kc-user-1",
            assistant_permissions={"wishlist": "write"},
        )
        self.friend = get_user_model().objects.create_user(username="bob", password="pw-12345!")
        Profile.objects.create(user=self.friend, display_name="Bob")

    def rpc(self, method, params=None):
        return self.client.post(
            "/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {access_token()}"},
        ).json()["result"]

    def call(self, tool, /, **arguments):
        result = self.rpc("tools/call", {"name": tool, "arguments": arguments})
        return result["content"][0]["text"], result["isError"]

    def test_wish_lists_stay_closed_until_the_user_opens_them(self):
        self.profile.assistant_permissions = {}
        self.profile.save()
        names = [tool["name"] for tool in self.rpc("tools/list")["tools"]]
        self.assertFalse([name for name in names if name.startswith("wish")])
        text, is_error = self.call("wish_lists_get")
        self.assertTrue(is_error)
        self.assertIn("Wunschlisten", text)

    def test_create_add_list_and_remove(self):
        text, is_error = self.call("wish_list_create", title="  Geburtstag  ")
        self.assertFalse(is_error)
        wish_list = WishList.objects.get(owner=self.user)
        self.assertEqual(wish_list.title, "Geburtstag")
        product = {
            "canonical": "https://www.amazon.de/dp/B0TEST1234",
            "title": "Kopfhörer",
            "price": Decimal("59.99"),
        }
        with patch("app.services.wishlist.fetch_product", return_value=product):
            text, is_error = self.call(
                "wish_list_add", url="https://www.amazon.de/dp/B0TEST1234?tag=x", priority="high"
            )
        self.assertFalse(is_error, text)
        item = WishListItem.objects.get()
        self.assertEqual((item.title, item.priority, item.wish_list), ("Kopfhörer", "high", wish_list))
        self.assertIn("Kopfhörer", text)
        text, _ = self.call("wish_lists_get", list_id=wish_list.pk)
        self.assertIn(f"item_id {item.pk}: Kopfhörer (Muss haben, 59,99 €)", text)
        text, is_error = self.call("wish_list_remove", item_id=item.pk)
        self.assertFalse(is_error)
        self.assertFalse(WishListItem.objects.exists())

    def test_add_needs_a_list_id_when_there_are_several(self):
        self.assertTrue(self.call("wish_list_add", url="https://example.com/p")[1])
        WishList.objects.create(owner=self.user, title="A")
        WishList.objects.create(owner=self.user, title="B")
        text, is_error = self.call("wish_list_add", url="https://example.com/p")
        self.assertTrue(is_error)
        self.assertIn("list_id", text)

    def test_shared_lists_are_read_only_and_never_show_reservations(self):
        theirs = WishList.objects.create(owner=self.friend, title="Bobs Liste")
        item = WishListItem.objects.create(wish_list=theirs, url="https://example.com/a", title="Buch")
        WishListItem.objects.create(wish_list=theirs, url="https://example.com/b", title="Weg", quantity=0)
        WishListShare.objects.create(wish_list=theirs, user=self.user)
        mine = WishList.objects.create(owner=self.user, title="Meine")
        own_item = WishListItem.objects.create(wish_list=mine, url="https://example.com/c", title="Rad")
        WishListShare.objects.create(wish_list=mine, user=self.friend)
        WishListReservation.objects.create(item=own_item, user=self.friend)

        overview, _ = self.call("wish_lists_get")
        self.assertIn(f"list_id {theirs.pk}: Bobs Liste von Bob", overview)
        text, _ = self.call("wish_lists_get", list_id=theirs.pk)
        self.assertIn("Buch", text)
        self.assertNotIn("Weg", text)
        own_text, _ = self.call("wish_lists_get", list_id=mine.pk)
        self.assertNotIn("reserv", own_text.lower())
        self.assertNotIn("schenkt", own_text.lower())

        self.assertTrue(self.call("wish_list_add", url="https://example.com/x", list_id=theirs.pk)[1])
        self.assertTrue(self.call("wish_list_remove", item_id=item.pk)[1])
        self.assertTrue(WishListItem.objects.filter(pk=item.pk).exists())

    def test_foreign_lists_stay_invisible(self):
        stranger = WishList.objects.create(owner=self.friend, title="Geheim")
        text, is_error = self.call("wish_lists_get", list_id=stranger.pk)
        self.assertTrue(is_error)
        self.assertNotIn("Geheim", text)


@override_settings(**MCP_SETTINGS)
class AssistantTaskTests(TestCase):
    def setUp(self):
        oidc_backchannel._jwks_cache[ISSUER] = (time.time(), {"k1": SIGNING_KEY.public_key()})
        self.addCleanup(oidc_backchannel._jwks_cache.pop, ISSUER, None)
        self.addCleanup(cache.clear)
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": True})
        self.user = get_user_model().objects.create_user(username="ada", password="pw-12345!")
        self.profile = Profile.objects.create(
            user=self.user,
            display_name="Ada",
            oidc_subject="kc-user-1",
            timezone_name="Europe/Berlin",
            assistant_permissions={"tasks": "write"},
        )
        self.friend = get_user_model().objects.create_user(username="bob", password="pw-12345!")
        Profile.objects.create(user=self.friend, display_name="Bob")

    def rpc(self, method, params=None):
        return self.client.post(
            "/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {access_token()}"},
        ).json()["result"]

    def call(self, tool, /, **arguments):
        result = self.rpc("tools/call", {"name": tool, "arguments": arguments})
        return result["content"][0]["text"], result["isError"]

    def test_tasks_stay_closed_until_the_user_opens_them(self):
        self.profile.assistant_permissions = {}
        self.profile.save()
        names = [tool["name"] for tool in self.rpc("tools/list")["tools"]]
        self.assertFalse([name for name in names if name.startswith("task")])
        text, is_error = self.call("tasks_get")
        self.assertTrue(is_error)
        self.assertIn("Tickets", text)

    def test_read_only_lists_but_cannot_add(self):
        self.profile.assistant_permissions = {"tasks": "read"}
        self.profile.save()
        names = [tool["name"] for tool in self.rpc("tools/list")["tools"]]
        self.assertEqual([name for name in names if name.startswith("task")], ["tasks_get"])
        _text, is_error = self.call("task_add", title="Steuer")
        self.assertTrue(is_error)
        self.assertFalse(Task.objects.exists())

    def test_tasks_follow_their_feature_flag(self):
        SystemSettings.objects.update_or_create(pk=1, defaults={"tasks_enabled": False})
        names = [tool["name"] for tool in self.rpc("tools/list")["tools"]]
        self.assertFalse([name for name in names if name.startswith("task")])

    def test_add_in_the_users_time_zone_and_list(self):
        task_list = TaskList.objects.create(owner=self.user, name="Arbeit")
        text, is_error = self.call(
            "task_add",
            title="  Bericht abgeben ",
            due="2026-12-24T14:00",
            priority="high",
            list_id=task_list.pk,
            description="Mit Anhang",
        )
        self.assertFalse(is_error, text)
        task = Task.objects.get()
        self.assertEqual(
            (task.title, task.priority, task.task_list, task.description, task.user),
            ("Bericht abgeben", "high", task_list, "Mit Anhang", self.user),
        )
        # 14:00 in Berlin is 13:00 UTC in winter.
        self.assertEqual(task.due_at, datetime(2026, 12, 24, 13, 0, tzinfo=UTC))
        self.assertIn(f"{task.key} „Bericht abgeben“", text)
        self.assertIn("in „Arbeit“", text)

    def test_add_with_a_date_only_gets_the_default_time(self):
        self.call("task_add", title="Müll", due="2026-12-24")
        task = Task.objects.get()
        self.assertEqual(task.due_at, datetime(2026, 12, 24, 8, 0, tzinfo=UTC))
        self.assertEqual(task.task_list, None)

    def test_add_refuses_foreign_lists_parents_and_bad_dates(self):
        foreign_list = TaskList.objects.create(owner=self.friend, name="Bobs")
        foreign_task = Task.objects.create(user=self.friend, title="Bobs Aufgabe")
        text, is_error = self.call("task_add", title="A", list_id=foreign_list.pk)
        self.assertTrue(is_error)
        self.assertIn("Projekt", text)
        _text, is_error = self.call("task_add", title="A", parent_id=foreign_task.pk)
        self.assertTrue(is_error)
        text, is_error = self.call("task_add", title="A", due="morgen")
        self.assertTrue(is_error)
        self.assertIn("2026-12-24", text)
        self.assertEqual(Task.objects.filter(user=self.user).count(), 0)

    def test_subtask_under_an_own_task(self):
        parent = Task.objects.create(user=self.user, title="Umzug")
        text, is_error = self.call("task_add", title="Kartons kaufen", parent_id=parent.pk)
        self.assertFalse(is_error, text)
        child = Task.objects.get(parent=parent)
        text, _ = self.call("tasks_get")
        self.assertIn(f"- task_id {parent.pk}: Umzug", text)
        self.assertIn(f"  - task_id {child.pk}: Kartons kaufen", text)

    def test_get_shows_own_assigned_and_shared_but_not_foreign_tasks(self):
        task_list = TaskList.objects.create(owner=self.user, name="Haus")
        own = Task.objects.create(
            user=self.user,
            title="Fenster putzen",
            task_list=task_list,
            priority="medium",
            due_at=timezone.now() - timedelta(days=1),
        )
        assigned = Task.objects.create(user=self.friend, title="Auto waschen", assignee=self.user)
        shared = Task.objects.create(user=self.friend, title="Party planen")
        TaskShare.objects.create(task=shared, user=self.user)
        Task.objects.create(user=self.friend, title="Geheim")
        Task.objects.create(user=self.user, title="Erledigt", is_done=True, completed_at=timezone.now())
        text, is_error = self.call("tasks_get")
        self.assertFalse(is_error)
        self.assertTrue(text.startswith("Heute ist "))
        self.assertIn(f"HAUS-1 (task_id {own.pk}): Fenster putzen (fällig", text)
        self.assertIn("(überfällig), Priorität mittel)", text)
        self.assertIn(f"task_id {assigned.pk}: Auto waschen (von Bob, dir zugewiesen)", text)
        self.assertIn(f"task_id {shared.pk}: Party planen (von Bob)", text)
        self.assertNotIn("Geheim", text)
        self.assertNotIn("Erledigt", text)
        self.assertIn(f"HAUS (list_id {task_list.pk}): Haus", text)
        # Overdue first, undated after it.
        self.assertLess(text.index("Fenster putzen"), text.index("Auto waschen"))
        text, _ = self.call("tasks_get", view="done")
        self.assertIn("Erledigt", text)
        self.assertNotIn("Fenster putzen", text)
        text, _ = self.call("tasks_get", view="today")
        self.assertIn("Fenster putzen", text)
        self.assertNotIn("Auto waschen", text)
        text, _ = self.call("tasks_get", list_id=task_list.pk)
        self.assertIn("Fenster putzen", text)
        self.assertNotIn("Auto waschen", text)

    def test_set_status_on_visible_tasks_only(self):
        assigned = Task.objects.create(user=self.friend, title="Auto waschen", assignee=self.user)
        foreign = Task.objects.create(user=self.friend, title="Geheim")
        text, is_error = self.call("task_set_status", task_id=assigned.pk)
        self.assertFalse(is_error, text)
        assigned.refresh_from_db()
        self.assertTrue(assigned.is_done)
        self.assertIsNotNone(assigned.completed_at)
        self.call("task_set_status", task_id=assigned.pk, status="in_progress")
        assigned.refresh_from_db()
        self.assertEqual(assigned.status, "in_progress")
        _text, is_error = self.call("task_set_status", task_id=foreign.pk)
        self.assertTrue(is_error)
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_done)

    def test_finishing_a_recurring_task_names_the_next_one(self):
        task = Task.objects.create(
            user=self.user,
            title="Pflanzen gießen",
            due_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
            recurrence_rule="WEEKLY",
        )
        text, is_error = self.call("task_set_status", task_id=task.pk, status="done")
        self.assertFalse(is_error, text)
        self.assertIn("nächste Wiederholung ist fällig 17.12.2026", text)
        self.assertEqual(Task.objects.filter(title="Pflanzen gießen", is_done=False).count(), 1)

    def test_reschedule_own_open_tasks_only(self):
        own = Task.objects.create(
            user=self.user, title="Zahnarzt", due_at=datetime(2026, 12, 10, 15, 30, tzinfo=UTC)
        )
        assigned = Task.objects.create(user=self.friend, title="Auto waschen", assignee=self.user)
        text, is_error = self.call("task_reschedule", task_id=own.pk, due="2026-12-12")
        self.assertFalse(is_error, text)
        own.refresh_from_db()
        # The time of day (16:30 in Berlin) stays.
        self.assertEqual(own.due_at, datetime(2026, 12, 12, 15, 30, tzinfo=UTC))
        self.call("task_reschedule", task_id=own.pk, due="2026-12-13T09:15")
        own.refresh_from_db()
        self.assertEqual(own.due_at, datetime(2026, 12, 13, 8, 15, tzinfo=UTC))
        _text, is_error = self.call("task_reschedule", task_id=assigned.pk, due="2026-12-12")
        self.assertTrue(is_error)

    def test_add_with_labels_and_weekly_recurrence(self):
        TaskLabel.objects.create(owner=self.user, name="Haushalt")
        TaskLabel.objects.create(owner=self.friend, name="Fremd")
        text, is_error = self.call(
            "task_add",
            title="Müll rausbringen",
            due="2026-12-14T19:00",
            labels=["#haushalt"],
            repeat="WEEKLY",
            repeat_weekdays=[0, 3],
            repeat_until="2027-03-01",
        )
        self.assertFalse(is_error, text)
        task = Task.objects.get()
        self.assertEqual([label.name for label in task.labels.all()], ["Haushalt"])
        self.assertEqual(
            (task.recurrence_rule, task.recurrence_weekdays, task.recurrence_until),
            ("WEEKLY", "0,3", date(2027, 3, 1)),
        )
        self.assertIn("#Haushalt", text)
        self.assertIn("wiederholt sich wöchentlich", text)
        text, is_error = self.call("task_add", title="X", labels=["Fremd"])
        self.assertTrue(is_error)
        self.assertIn("Deine Labels: #Haushalt", text)
        text, _ = self.call("tasks_get")
        self.assertIn("Deine Labels: #Haushalt", text)

    def test_update_changes_only_the_given_fields(self):
        home = TaskList.objects.create(owner=self.user, name="Haus")
        label = TaskLabel.objects.create(owner=self.user, name="Dringend")
        task = Task.objects.create(
            user=self.user,
            title="Fenster putzen",
            description="Alle",
            priority="low",
            task_list=home,
            due_at=datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
            assignee=self.friend,
        )
        task.labels.add(label)
        TaskShare.objects.create(task=task, user=self.friend)
        text, is_error = self.call(
            "task_update", task_id=task.pk, title="Fenster putzen (innen)", priority="high"
        )
        self.assertFalse(is_error, text)
        task.refresh_from_db()
        self.assertEqual(
            (task.title, task.description, task.priority, task.task_list, task.assignee),
            ("Fenster putzen (innen)", "Alle", "high", home, self.friend),
        )
        self.assertEqual(task.due_at, datetime(2026, 12, 14, 8, 0, tzinfo=UTC))
        self.assertEqual(list(task.labels.all()), [label])
        self.assertTrue(TaskShare.objects.filter(task=task, user=self.friend).exists())
        self.call("task_update", task_id=task.pk, due="", list_id=0, labels=[], description="")
        task.refresh_from_db()
        self.assertEqual((task.due_at, task.task_list, task.description), (None, None, ""))
        self.assertFalse(task.labels.exists())

    def test_update_due_later_rearms_reminders_and_stops_recurrence(self):
        task = Task.objects.create(
            user=self.user,
            title="Pflanzen",
            due_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
            recurrence_rule="DAILY",
            email_notified_at=timezone.now(),
        )
        self.call("task_update", task_id=task.pk, due="2099-12-20", repeat="none")
        task.refresh_from_db()
        self.assertEqual(task.due_at, datetime(2099, 12, 20, 8, 0, tzinfo=UTC))
        self.assertIsNone(task.email_notified_at)
        self.assertEqual(task.recurrence_rule, "none")

    def test_update_sets_and_clears_the_start_date(self):
        task = Task.objects.create(user=self.user, title="Planen")
        text, is_error = self.call("task_update", task_id=task.pk, start="2026-12-01")
        self.assertFalse(is_error, text)
        task.refresh_from_db()
        self.assertEqual(task.start_date, date(2026, 12, 1))
        text, is_error = self.call("task_update", task_id=task.pk, start="morgen")
        self.assertTrue(is_error)
        self.call("task_update", task_id=task.pk, start="")
        task.refresh_from_db()
        self.assertIsNone(task.start_date)

    def test_changes_through_the_assistant_land_in_the_ticket_history(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        text, is_error = self.call("task_add", title="Login reparieren", list_id=project.pk)
        self.assertFalse(is_error, text)
        task = Task.objects.get(title="Login reparieren")
        self.call("task_update", task_id=task.pk, priority="high")
        self.call("task_set_status", task_id=task.pk, status="in_review")
        events = list(
            task.events.order_by("created_at", "id").values_list("field", "new_value", "via_assistant")
        )
        self.assertEqual(
            events, [("created", "", True), ("priority", "Hoch", True), ("status", "In Review", True)]
        )

    def test_update_and_delete_only_own_tasks(self):
        assigned = Task.objects.create(user=self.friend, title="Auto waschen", assignee=self.user)
        for name, arguments in (("task_update", {"title": "Weg"}), ("task_delete", {})):
            text, is_error = self.call(name, task_id=assigned.pk, **arguments)
            self.assertTrue(is_error)
            self.assertIn("eigenen Aufgaben", text)
        assigned.refresh_from_db()
        self.assertEqual(assigned.title, "Auto waschen")
        own = Task.objects.create(user=self.user, title="Eigenes")
        _text, is_error = self.call("task_update", task_id=own.pk)
        self.assertTrue(is_error)

    def test_delete_moves_the_task_and_its_subtasks_to_the_trash(self):
        parent = Task.objects.create(user=self.user, title="Umzug")
        Task.objects.create(user=self.user, title="Kartons", parent=parent)
        text, is_error = self.call("task_delete", task_id=parent.pk)
        self.assertFalse(is_error, text)
        self.assertIn("mit 1 Unteraufgaben", text)
        self.assertFalse(Task.objects.exists())
        self.assertEqual(TrashedItem.objects.get(user=self.user).item_count, 2)


def berlin(*args):
    return datetime(*args, tzinfo=ZoneInfo("Europe/Berlin"))


@override_settings(**MCP_SETTINGS)
class AssistantTicketTests(TestCase):
    """Tickets by key: "mach LUNORA-2" means read it, then move it through the stages."""

    setUp = AssistantTaskTests.setUp
    rpc = AssistantTaskTests.rpc
    call = AssistantTaskTests.call

    def test_tickets_list_and_comment_for_tickets_given_to_claude(self):
        from app.models import Release, TaskComment, TicketLink

        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        release = Release.objects.create(task_list=project, name="1.0")
        mine = Task.objects.create(user=self.user, title="API bauen", task_list=project, release=release)
        other = Task.objects.create(user=self.user, title="UI", task_list=project, stage="in_review")
        Task.objects.create(user=self.user, title="Alt", task_list=project, is_done=True)
        TicketLink.objects.create(from_task=other, to_task=mine)

        text, is_error = self.call("tickets_list", project="lunora", release="1.0")
        self.assertFalse(is_error, text)
        self.assertIn("LUNORA-1: API bauen (Offen, Aufgabe, Release 1.0, blockiert)", text)
        self.assertNotIn("LUNORA-2", text)
        text, _ = self.call("tickets_list", project="lunora", status="in_review")
        self.assertIn("LUNORA-2: UI", text)
        self.assertNotIn("LUNORA-1", text)
        text, _ = self.call("tickets_list", status="all", query="alt")
        self.assertIn("LUNORA-3", text)
        _text, is_error = self.call("tickets_list", status="fertig")
        self.assertTrue(is_error)

        text, _ = self.call("ticket_get", key="LUNORA-1")
        self.assertIn("Bearbeiter:", text)
        self.assertIn("Release: 1.0", text)
        self.assertIn("wird blockiert von LUNORA-2 [In Review] UI", text)

        text, is_error = self.call("ticket_comment", key="LUNORA-1", text="Erster Entwurf steht.")
        self.assertFalse(is_error, text)
        comment = TaskComment.objects.get()
        self.assertEqual((comment.task, comment.author, comment.via_assistant), (mine, self.user, True))
        _text, is_error = self.call("ticket_comment", key="LUNORA-1", text="   ")
        self.assertTrue(is_error)

    def test_create_read_and_move_a_ticket_by_key(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        text, is_error = self.call("task_add", title="Tickets", project="lunora", kind="epic")
        self.assertFalse(is_error, text)
        self.assertIn("LUNORA-1", text)
        text, is_error = self.call(
            "task_add", title="MCP", project="LUNORA", kind="story", epic="LUNORA-1", description="Werkzeuge"
        )
        self.assertFalse(is_error, text)
        story = Task.objects.get(title="MCP")
        self.assertEqual((story.key, story.kind, story.epic.key), ("LUNORA-2", "story", "LUNORA-1"))
        self.call("task_add", title="Tests", parent="LUNORA-2")
        self.assertEqual(Task.objects.get(title="Tests").key, "LUNORA-3")

        text, is_error = self.call("ticket_get", key="lunora-2")
        self.assertFalse(is_error, text)
        for part in (
            "LUNORA-2 (Story",
            "Status: Offen",
            "Epic: LUNORA-1 Tickets",
            "Werkzeuge",
            "LUNORA-3 [Offen] Tests",
        ):
            self.assertIn(part, text)
        text, _ = self.call("ticket_get", key="LUNORA-1")
        self.assertIn("Tickets im Epic:\n- LUNORA-2 [Offen] MCP", text)

        for status, label in (
            ("in_progress", "In Arbeit"),
            ("in_review", "In Review"),
            ("in_test", "In Test"),
        ):
            text, is_error = self.call("task_set_status", key="LUNORA-2", status=status)
            self.assertFalse(is_error, text)
            self.assertEqual(text, f"LUNORA-2 „MCP“ ist jetzt {label}.")
        text, _ = self.call("tasks_get")
        self.assertIn("- LUNORA-2 (task_id", text)
        self.assertIn("In Test", text)
        self.assertIn("- LUNORA (list_id", text)
        self.call("task_set_status", key="LUNORA-2", status="done")
        story.refresh_from_db()
        self.assertTrue(story.is_done)
        self.assertEqual(project.tasks.count(), 3)

    def test_update_keeps_the_epic_and_checks_keys(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        epic = Task.objects.create(user=self.user, title="Epic", task_list=project, kind=Task.KIND_EPIC)
        story = Task.objects.create(user=self.user, title="Story", task_list=project, epic=epic)
        text, is_error = self.call("task_update", key="LUNORA-2", priority="high")
        self.assertFalse(is_error, text)
        story.refresh_from_db()
        self.assertEqual((story.priority, story.epic), ("high", epic))
        text, is_error = self.call("task_update", key="LUNORA-2", epic="LUNORA-2")
        self.assertTrue(is_error)
        self.assertIn("epic muss ein offenes eigenes Epic sein.", text)
        text, is_error = self.call("task_update", key="LUNORA-9", title="x")
        self.assertTrue(is_error)
        self.assertIn("LUNORA-9", text)
        text, is_error = self.call("task_add", title="x", project="NOPE")
        self.assertTrue(is_error)
        self.assertIn("NOPE", text)
        _text, is_error = self.call("task_set_status", status="done")
        self.assertTrue(is_error)

    def test_foreign_tickets_stay_hidden(self):
        project = TaskList.objects.create(owner=self.friend, name="Bobs", key="BOB")
        Task.objects.create(user=self.friend, title="Geheim", task_list=project)
        text, is_error = self.call("ticket_get", key="BOB-1")
        self.assertTrue(is_error)
        self.assertNotIn("Geheim", text)

    def test_projects_releases_and_full_ticket_edit(self):
        from app.models import Release, TicketEvent, TicketLink

        colleague = get_user_model().objects.create_user(
            username="mia", email="mia@example.com", password="pw"
        )
        text, is_error = self.call(
            "project_create", name="Haushalt", key="HAUS", color="green", repository="ada/haus"
        )
        self.assertFalse(is_error, text)
        project = TaskList.objects.get(key="HAUS")
        self.assertEqual((project.owner, project.color), (self.user, "green"))
        self.assertEqual(project.repository.full_name, "ada/haus")
        for taken_or_bare in ({"name": "Haushalt", "repository": "ada/x"}, {"name": "Garten"}):
            _text, is_error = self.call("project_create", **taken_or_bare)
            self.assertTrue(is_error)
        text, is_error = self.call("project_update", project="haus", name="Wohnung")
        self.assertFalse(is_error, text)
        project.refresh_from_db()
        self.assertEqual(project.name, "Wohnung")

        text, is_error = self.call("release_save", project="HAUS", name="Frühjahr", date="2027-03-01")
        self.assertFalse(is_error, text)
        text, is_error = self.call(
            "release_save", project="HAUS", name="frühjahr", rename_to="März", released=True
        )
        self.assertFalse(is_error, text)
        release = Release.objects.get()
        self.assertEqual((release.name, str(release.release_date)), ("März", "2027-03-01"))
        self.assertIsNotNone(release.released_at)

        self.call("task_add", title="Keller", project="HAUS")
        self.call("task_add", title="Dachboden", project="HAUS")
        text, is_error = self.call(
            "task_update",
            key="HAUS-1",
            assignee="mia@example.com",
            release="märz",
            priority="high",
        )
        self.assertFalse(is_error, text)
        ticket = Task.objects.get(title="Keller")
        self.assertEqual(
            (ticket.assignee, ticket.release, ticket.priority),
            (colleague, release, "high"),
        )
        self.assertTrue(TicketEvent.objects.filter(task=ticket, field="release", via_assistant=True).exists())
        _text, is_error = self.call("task_update", key="HAUS-1", release="Gibtsnicht", title="Neu")
        self.assertTrue(is_error)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "Keller")  # the failed call changed nothing

        text, is_error = self.call("task_update", key="HAUS-2", parent="HAUS-1")
        self.assertFalse(is_error, text)
        self.assertEqual(Task.objects.get(title="Dachboden").parent, ticket)
        self.call("task_update", key="HAUS-2", parent="")
        self.assertIsNone(Task.objects.get(title="Dachboden").parent)

        text, is_error = self.call("ticket_link", key="HAUS-1", other="HAUS-2", kind="blocks")
        self.assertFalse(is_error, text)
        self.assertTrue(TicketLink.objects.filter(from_task=ticket, kind="blocks").exists())
        text, is_error = self.call("ticket_link", key="HAUS-2", other="HAUS-1", remove=True)
        self.assertFalse(is_error, text)
        self.assertFalse(TicketLink.objects.exists())

        text, _ = self.call("releases_get", project="HAUS")
        self.assertIn("März: ", text)
        self.assertIn("veröffentlicht, 0 von 1 Tickets erledigt", text)
        text, is_error = self.call("release_delete", project="HAUS", name="März")
        self.assertFalse(is_error, text)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.release)

        text, is_error = self.call("project_delete", project="HAUS")
        self.assertFalse(is_error, text)
        self.assertFalse(TaskList.objects.filter(key="HAUS").exists())
        self.assertEqual(Task.objects.filter(task_list=None).count(), 2)

    def test_project_tools_only_touch_own_projects(self):
        stranger = get_user_model().objects.create_user(username="fremd", password="pw")
        TaskList.objects.create(owner=stranger, name="Fremd", key="FREMD")
        for tool in ("project_update", "project_delete", "releases_get"):
            _text, is_error = self.call(tool, project="FREMD", name="X")
            self.assertTrue(is_error, tool)
        self.assertTrue(TaskList.objects.filter(key="FREMD", name="Fremd").exists())

    def test_board_and_sprints_distinguish_active_sprint_from_backlog(self):
        from app.models import Release, Sprint, TicketLink

        lunora = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        remote = TaskList.objects.create(owner=self.user, name="YFRemote", key="REMOTE")
        label = TaskLabel.objects.create(owner=self.user, name="Backend")
        release = Release.objects.create(task_list=lunora, name="2.0")

        active = Sprint.objects.create(
            owner=self.user,
            name="Sprint 1",
            goal="MCP fertigstellen",
            state=Sprint.STATE_ACTIVE,
            start_date=date(2026, 12, 7),
            end_date=date(2026, 12, 21),
            started_at=timezone.now(),
        )
        planned = Sprint.objects.create(
            owner=self.user, name="Sprint 2", state=Sprint.STATE_PLANNED, is_infinite=True
        )
        completed = Sprint.objects.create(
            owner=self.user, name="Sprint 0", state=Sprint.STATE_COMPLETED, completed_at=timezone.now()
        )

        epic = Task.objects.create(user=self.user, title="MCP Epic", task_list=lunora, kind=Task.KIND_EPIC)
        t_open = Task.objects.create(
            user=self.user, title="Sprint-Aufgabe", task_list=lunora, sprint=active, priority="high"
        )
        t_prog = Task.objects.create(
            user=self.user,
            title="In Arbeit Ticket",
            task_list=remote,
            sprint=active,
            stage=Task.STATUS_IN_PROGRESS,
            kind=Task.KIND_BUG,
        )
        t_done = Task.objects.create(
            user=self.user,
            title="Fertig auf Board",
            task_list=lunora,
            sprint=active,
            stage=Task.STATUS_DONE,
            is_done=True,
            completed_at=timezone.now(),
        )
        t_archived = Task.objects.create(
            user=self.user,
            title="Archiviertes Ticket",
            task_list=lunora,
            sprint=completed,
            stage=Task.STATUS_DONE,
            is_done=True,
            completed_at=timezone.now(),
            archived_at=timezone.now(),
        )
        t_planned = Task.objects.create(
            user=self.user, title="Geplantes Ticket", task_list=lunora, sprint=planned, release=release
        )
        t_backlog = Task.objects.create(
            user=self.user, title="Backlog-Idee", task_list=lunora, epic=epic, kind=Task.KIND_STORY
        )
        t_backlog.labels.add(label)
        TicketLink.objects.create(from_task=t_prog, to_task=t_open, kind=TicketLink.KIND_BLOCKS)

        text, is_error = self.call("ticket_board_get")
        self.assertFalse(is_error, text)
        self.assertIn("Aktiver Sprint: „Sprint 1“", text)
        self.assertIn("Ziel: MCP fertigstellen", text)
        self.assertIn("1 von 3 erledigt (33 %)", text)
        self.assertIn(f"{t_open.key}: Sprint-Aufgabe", text)
        self.assertIn("blockiert", text)
        self.assertIn(f"{t_prog.key}: In Arbeit Ticket", text)
        self.assertIn(f"{t_done.key}: Fertig auf Board", text)
        self.assertNotIn(t_backlog.title, text)
        self.assertNotIn(t_archived.title, text)
        self.assertIn("Backlog: 1 offenes Ticket", text)
        self.assertIn("Archiv: 1 archiviertes Ticket", text)
        self.assertIn("Geplante Sprints: „Sprint 2“", text)

        text, is_error = self.call("ticket_board_get", project="LUNORA")
        self.assertFalse(is_error, text)
        self.assertIn(t_open.key, text)
        self.assertNotIn(t_prog.key, text)

        text, is_error = self.call("sprints_get", include_tickets=True)
        self.assertFalse(is_error, text)
        self.assertIn("„Sprint 1“ (Aktiv", text)
        self.assertIn("„Sprint 2“ (Geplant", text)
        self.assertIn("Unendlich", text)
        self.assertNotIn("Sprint 0", text)
        self.assertIn(f"  - {t_open.key} [Offen] Sprint-Aufgabe", text)
        self.assertIn("Backlog: 1 offenes Ticket.", text)

        text, is_error = self.call("sprints_get", state="completed")
        self.assertFalse(is_error, text)
        self.assertIn("Sprint 0", text)
        self.assertNotIn("Sprint 1", text)

        text, is_error = self.call("tickets_list", sprint="active")
        self.assertFalse(is_error, text)
        self.assertIn(t_open.key, text)
        self.assertIn("Sprint Sprint 1", text)
        self.assertIn("blockiert", text)
        self.assertIn(t_prog.key, text)
        self.assertNotIn(t_backlog.key, text)
        self.assertNotIn(epic.key, text)

        text, is_error = self.call("tickets_list", sprint="backlog")
        self.assertFalse(is_error, text)
        self.assertIn(t_backlog.key, text)
        self.assertIn("#Backend", text)
        self.assertNotIn(t_open.key, text)
        self.assertNotIn(f"- {epic.key}:", text)

        text, is_error = self.call("tickets_list", sprint="Sprint 2", release="2.0")
        self.assertFalse(is_error, text)
        self.assertIn(t_planned.key, text)
        self.assertNotIn(t_open.key, text)

        text, is_error = self.call("tickets_list", status="todo", sprint="active")
        self.assertFalse(is_error, text)
        self.assertIn(t_open.key, text)
        self.assertNotIn(t_prog.key, text)

        text, is_error = self.call("tickets_list", status="all", archived="only")
        self.assertFalse(is_error, text)
        self.assertIn(t_archived.key, text)
        self.assertIn("archiviert", text)
        self.assertNotIn(t_open.key, text)

        text, is_error = self.call("tickets_list", kind="bug", label="backend")
        self.assertFalse(is_error, text)
        self.assertIn("Keine Tickets gefunden.", text)
        text, is_error = self.call("tickets_list", kind="story", label="Backend")
        self.assertFalse(is_error, text)
        self.assertIn(t_backlog.key, text)

    def test_sprint_lifecycle_and_ticket_sprint_movement(self):
        from app.models import Sprint, TicketEvent

        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        t1 = Task.objects.create(user=self.user, title="Eins", task_list=project)
        t2 = Task.objects.create(user=self.user, title="Zwei", task_list=project)
        epic = Task.objects.create(user=self.user, title="Epic", task_list=project, kind=Task.KIND_EPIC)

        text, is_error = self.call(
            "sprint_save",
            name="Sprint A",
            goal="Erstes Ziel",
            start_date="2026-12-14",
            end_date="2026-12-28",
        )
        self.assertFalse(is_error, text)
        sprint_a = Sprint.objects.get(name="Sprint A")
        self.assertEqual((sprint_a.state, sprint_a.goal), (Sprint.STATE_PLANNED, "Erstes Ziel"))

        text, is_error = self.call("sprint_save", name="Sprint A", rename_to="Sprint Alpha", is_infinite=True)
        self.assertFalse(is_error, text)
        sprint_a.refresh_from_db()
        self.assertEqual(
            (sprint_a.name, sprint_a.is_infinite, sprint_a.end_date), ("Sprint Alpha", True, None)
        )

        text, is_error = self.call("sprint_start", sprint="Sprint Alpha", goal="Aktiviert")
        self.assertFalse(is_error, text)
        sprint_a.refresh_from_db()
        self.assertEqual((sprint_a.state, sprint_a.goal), (Sprint.STATE_ACTIVE, "Aktiviert"))

        text, is_error = self.call(
            "ticket_sprint", keys=[t1.key, t2.key], sprint="active", stage="in_progress"
        )
        self.assertFalse(is_error, text)
        t1.refresh_from_db()
        t2.refresh_from_db()
        self.assertEqual(
            (t1.sprint, t1.stage, t2.sprint, t2.stage), (sprint_a, "in_progress", sprint_a, "in_progress")
        )
        self.assertTrue(TicketEvent.objects.filter(task=t1, field="sprint", via_assistant=True).exists())

        # Epics cannot be placed in a sprint.
        _text, is_error = self.call("ticket_sprint", key=epic.key, sprint="active")
        self.assertTrue(is_error)

        # Create a ticket directly into the active sprint and a working column.
        text, is_error = self.call(
            "task_add", title="Drei", project="LUNORA", sprint="active", stage="in_review"
        )
        self.assertFalse(is_error, text)
        t3 = Task.objects.get(title="Drei")
        self.assertEqual((t3.sprint, t3.stage), (sprint_a, "in_review"))
        self.assertIn("Sprint „Sprint Alpha“", text)

        # Move one ticket back to the backlog via task_update.
        text, is_error = self.call("task_update", key=t3.key, sprint="backlog")
        self.assertFalse(is_error, text)
        t3.refresh_from_db()
        self.assertIsNone(t3.sprint)

        # Mark t1 done, create a planned target sprint, and complete Sprint Alpha.
        self.call("task_set_status", key=t1.key, status="done")
        self.call("sprint_save", name="Sprint Beta")
        sprint_b = Sprint.objects.get(name="Sprint Beta")
        text, is_error = self.call("sprint_complete", target_sprint="Sprint Beta")
        self.assertFalse(is_error, text)
        self.assertIn("1 erledigt, 1 offenes in Sprint „Sprint Beta“ verschoben", text)
        sprint_a.refresh_from_db()
        t2.refresh_from_db()
        self.assertEqual(sprint_a.state, Sprint.STATE_COMPLETED)
        self.assertEqual(t2.sprint, sprint_b)
        self.assertTrue(
            TicketEvent.objects.filter(
                task=t2, field="sprint", new_value="Sprint Beta", via_assistant=True
            ).exists()
        )

        text, is_error = self.call("sprint_delete", sprint=str(sprint_b.pk))
        self.assertFalse(is_error, text)
        self.assertFalse(Sprint.objects.filter(pk=sprint_b.pk).exists())
        t2.refresh_from_db()
        self.assertIsNone(t2.sprint)

        # Foreign sprints stay protected.
        foreign_sprint = Sprint.objects.create(
            owner=self.friend, name="Bobs Sprint", state=Sprint.STATE_PLANNED
        )
        for tool, args in (
            ("sprint_start", {"sprint": str(foreign_sprint.pk)}),
            ("sprint_delete", {"sprint": str(foreign_sprint.pk)}),
            ("sprint_save", {"sprint_id": foreign_sprint.pk, "goal": "Hack"}),
        ):
            _text, is_error = self.call(tool, **args)
            self.assertTrue(is_error, tool)

    def test_ticket_archive_unarchive_and_all_done(self):
        from app.models import Sprint, TicketEvent

        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        sprint = Sprint.objects.create(owner=self.user, name="Sprint 1", state=Sprint.STATE_ACTIVE)
        t_open = Task.objects.create(user=self.user, title="Offen", task_list=project, sprint=sprint)
        t_done1 = Task.objects.create(
            user=self.user, title="Fertig 1", task_list=project, sprint=sprint, is_done=True, stage="done"
        )
        t_done2 = Task.objects.create(
            user=self.user, title="Fertig 2", task_list=project, sprint=sprint, is_done=True, stage="done"
        )

        # Open tickets cannot be archived.
        _text, is_error = self.call("ticket_archive", key=t_open.key)
        self.assertTrue(is_error)

        text, is_error = self.call("ticket_archive", key=t_done1.key)
        self.assertFalse(is_error, text)
        t_done1.refresh_from_db()
        self.assertIsNotNone(t_done1.archived_at)
        self.assertTrue(
            TicketEvent.objects.filter(task=t_done1, field="archive", via_assistant=True).exists()
        )

        text, is_error = self.call("ticket_archive", key=t_done1.key, unarchive=True)
        self.assertFalse(is_error, text)
        t_done1.refresh_from_db()
        self.assertIsNone(t_done1.archived_at)

        text, is_error = self.call("ticket_archive", all_done=True, sprint="active", project="LUNORA")
        self.assertFalse(is_error, text)
        self.assertIn("2 erledigte Tickets archiviert.", text)
        t_done1.refresh_from_db()
        t_done2.refresh_from_db()
        t_open.refresh_from_db()
        self.assertIsNotNone(t_done1.archived_at)
        self.assertIsNotNone(t_done2.archived_at)
        self.assertIsNone(t_open.archived_at)

    def test_ticket_get_shows_sprint_labels_shares_history_and_time(self):
        from app.models import Sprint

        TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        Sprint.objects.create(owner=self.user, name="Sprint 5", state=Sprint.STATE_ACTIVE)
        TaskLabel.objects.create(owner=self.user, name="Wichtig")
        self.call(
            "task_add",
            title="Vollständig",
            project="LUNORA",
            sprint="active",
            start="2026-12-10",
            labels=["Wichtig"],
            shared_with=["Bob"],
        )
        ticket = Task.objects.get(title="Vollständig")
        self.assertTrue(TaskShare.objects.filter(task=ticket, user=self.friend).exists())

        self.call("ticket_comment", key=ticket.key, text="Erster Kommentar")
        self.call("ticket_time", action="log", key=ticket.key, minutes=45, date="2026-12-11")

        text, is_error = self.call("ticket_get", key=ticket.key, include_history=True)
        self.assertFalse(is_error, text)
        for part in (
            "Sprint: Sprint 5 (Aktiv",
            "Start: 10.12.2026",
            "Labels: #Wichtig",
            "Geteilt mit: Bob",
            "Erfasste Zeit: 45 min",
            "[comment_id ",
            "über KI-Assistent",
            "Verlauf (neueste zuerst):",
            "hat das Ticket erstellt",
        ):
            self.assertIn(part, text)

    def test_projects_get_comment_edit_labels_and_time_tracking(self):
        from app.models import TaskComment, TaskTimeEntry

        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        epic = Task.objects.create(user=self.user, title="Plattform", task_list=project, kind=Task.KIND_EPIC)
        ticket = Task.objects.create(user=self.user, title="Suche", task_list=project, epic=epic)

        text, is_error = self.call("projects_get")
        self.assertFalse(is_error, text)
        self.assertIn("LUNORA (list_id", text)
        self.assertIn("2 offen, 0 erledigt", text)

        text, is_error = self.call("projects_get", project="LUNORA")
        self.assertFalse(is_error, text)
        self.assertIn("Projekt LUNORA „Lunora“", text)
        self.assertIn(f"{epic.key}: Plattform", text)

        # Comment add, edit, delete
        text, is_error = self.call("ticket_comment", key=ticket.key, text="Alt")
        self.assertFalse(is_error, text)
        comment = TaskComment.objects.get()
        text, is_error = self.call("ticket_comment_edit", comment_id=comment.pk, text="Neu")
        self.assertFalse(is_error, text)
        comment.refresh_from_db()
        self.assertEqual(comment.body, "Neu")
        text, is_error = self.call("ticket_comment_edit", comment_id=comment.pk, delete=True)
        self.assertFalse(is_error, text)
        self.assertFalse(TaskComment.objects.exists())

        # Labels create & delete
        text, is_error = self.call("label_create", name="Frontend", color="green")
        self.assertFalse(is_error, text)
        self.assertTrue(TaskLabel.objects.filter(owner=self.user, name="Frontend", color="green").exists())
        _text, is_error = self.call("label_create", name="frontend")
        self.assertTrue(is_error)
        text, is_error = self.call("label_delete", name="#Frontend")
        self.assertFalse(is_error, text)
        self.assertFalse(TaskLabel.objects.filter(owner=self.user, name="Frontend").exists())

        # Time tracking: start, stop, log
        text, is_error = self.call("ticket_time", action="start", key=ticket.key)
        self.assertFalse(is_error, text)
        self.assertTrue(
            TaskTimeEntry.objects.filter(user=self.user, task=ticket, ended_at__isnull=True).exists()
        )
        text, is_error = self.call("ticket_time", action="stop")
        self.assertFalse(is_error, text)
        self.assertFalse(TaskTimeEntry.objects.filter(user=self.user, ended_at__isnull=True).exists())
        text, is_error = self.call("ticket_time", action="log", key=ticket.key, minutes=30)
        self.assertFalse(is_error, text)
        self.assertIn("30 min", text)
        self.assertEqual(TaskTimeEntry.objects.filter(user=self.user, task=ticket).count(), 1)

    def _attach(self, task, name, data, kind="image"):
        attachment = TicketAttachment(task=task, kind=kind, original_name=name, size=len(data))
        attachment.file.save(name, ContentFile(data))
        return attachment

    def _picture(self, size, image_format="PNG", **options):
        output = io.BytesIO()
        Image.new("RGB", size, (200, 30, 30)).save(output, image_format, **options)
        return output.getvalue()

    def _ticket(self, user, key):
        project = TaskList.objects.create(owner=user, name=key, key=key)
        return Task.objects.create(user=user, title="Absturz", task_list=project)

    def _show(self, attachment):
        return self.rpc(
            "tools/call",
            {"name": "ticket_attachment_get", "arguments": {"attachment_id": str(attachment.file_id)}},
        )

    def test_ticket_get_lists_attachments_and_pictures_can_be_seen(self):
        self.profile.assistant_permissions = {"tasks": "read"}
        self.profile.save()
        ticket = self._ticket(self.user, "MIRROR")
        data = self._picture((40, 30))
        screenshot = self._attach(ticket, "screen.png", data)
        log = self._attach(ticket, "fehler.log", b"Traceback", kind="file")

        text, _is_error = self.call("ticket_get", key=ticket.key)
        self.assertIn(f"[attachment_id {screenshot.file_id}] screen.png (image/png, ", text)
        self.assertIn(f"[attachment_id {log.file_id}] fehler.log (text/plain", text)

        result = self._show(screenshot)
        self.assertFalse(result["isError"])
        label, image = result["content"]
        self.assertEqual(label, {"type": "text", "text": f"{ticket.key}: screen.png"})
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
        self.assertEqual(base64.b64decode(image["data"]), data)

        refused = self._show(log)
        self.assertTrue(refused["isError"])
        self.assertIn("kein Bild", refused["content"][0]["text"])

    def test_attachments_follow_the_tickets_access_and_the_users_choice(self):
        foreign = self._ticket(self.friend, "BOB")
        attachment = self._attach(foreign, "geheim.png", self._picture((40, 30)))
        refused = self._show(attachment)
        self.assertTrue(refused["isError"])
        self.assertEqual([block["type"] for block in refused["content"]], ["text"])
        self.assertNotIn("geheim", refused["content"][0]["text"])
        for bad in ("quatsch", 7, None):
            self.assertTrue(self.call("ticket_attachment_get", attachment_id=bad)[1])

        TaskShare.objects.create(task=foreign, user=self.user)
        self.assertFalse(self._show(attachment)["isError"])
        self.profile.assistant_permissions = {"tasks": "none"}
        self.profile.save()
        self.assertTrue(self._show(attachment)["isError"])

    def _add(self, key, filename, data, **arguments):
        return self.call(
            "ticket_attachment_add",
            key=key,
            filename=filename,
            data_base64=base64.b64encode(data).decode("ascii"),
            **arguments,
        )

    def test_assistant_attaches_a_picture_under_a_new_comment(self):
        from app.models import TaskComment, TicketEvent

        ticket = self._ticket(self.user, "LUNORA")
        # Noise does not compress: the request is far above the endpoint's old 64 KB limit.
        noise = Image.frombytes("RGB", (300, 300), random.Random(1).randbytes(300 * 300 * 3))
        output = io.BytesIO()
        noise.save(output, "PNG")
        data = output.getvalue()
        self.assertGreater(len(data), 200_000)

        text, is_error = self._add(ticket.key, "vergleich.png", data, comment="Links alt, rechts neu.")
        self.assertFalse(is_error, text)
        attachment = TicketAttachment.objects.get()
        comment = TaskComment.objects.get()
        self.assertIn(f"attachment_id {attachment.file_id}", text)
        self.assertIn(f"comment_id {comment.pk}", text)
        self.assertEqual(
            (attachment.task, attachment.uploaded_by, attachment.kind, attachment.content_type),
            (ticket, self.user, TicketAttachment.KIND_IMAGE, "image/png"),
        )
        self.assertEqual((attachment.comment, attachment.via_assistant), (comment, True))
        self.assertTrue(comment.via_assistant)
        with attachment.file.open("rb") as handle:
            self.assertEqual(handle.read(), data)
        event = TicketEvent.objects.get(task=ticket, field="attachment")
        self.assertEqual((event.new_value, event.via_assistant), ("vergleich.png", True))
        self.assertTrue(
            AuditLogEntry.objects.filter(
                action=AuditLogEntry.ACTION_ASSISTANT_CALL,
                summary__contains=f"Bild an Ticket anhängen ({ticket.key})",
            ).exists()
        )

        text, _is_error = self.call("ticket_get", key=ticket.key)
        self.assertIn("vergleich.png (image/png, 2", text)
        self.assertIn(f"unter comment_id {comment.pk}, über KI-Assistent)", text)

        self.client.force_login(self.user)
        page = self.client.get(f"/browse/{ticket.key}/").content.decode()
        self.assertIn('class="ticket-comment-images"', page)
        self.assertIn(f"/{attachment.file_id}/inline", page)
        self.assertIn("über KI-Assistent", page)

        # Without a comment it is a plain attachment.
        text, is_error = self._add(ticket.key, "zweites.jpg", self._picture((40, 30), "JPEG"))
        self.assertFalse(is_error, text)
        self.assertNotIn("comment_id", text)
        self.assertIsNone(TicketAttachment.objects.get(original_name="zweites.jpg").comment)
        self.assertEqual(TaskComment.objects.count(), 1)

    def test_attaching_refuses_what_is_not_a_fitting_picture(self):
        from app.models import TaskComment

        ticket = self._ticket(self.user, "LUNORA")
        png = self._picture((40, 30))
        refusals = [
            ("bild.gif", png, {}),  # not an allowed type
            ("bild.jpg", png, {}),  # name and real format differ
            ("bild.png", b"<html>kein Bild</html>", {}),
            ("bild.png", png, {"comment": "x" * 2001}),
            ("", png, {}),
        ]
        for filename, data, extra in refusals:
            text, is_error = self._add(ticket.key, filename, data, **extra)
            self.assertTrue(is_error, filename)
        text, is_error = self.call(
            "ticket_attachment_add", key=ticket.key, filename="bild.png", data_base64="%%nicht base64%%"
        )
        self.assertTrue(is_error)
        self.assertIn("Base64", text)
        with patch("app.services.assistant_access.NOTE_IMAGE_MAX_BYTES", 1000):
            text, is_error = self._add(
                ticket.key, "bild.png", self._picture((400, 400), "PNG", compress_level=0)
            )
        self.assertTrue(is_error)
        self.assertFalse(TicketAttachment.objects.exists())
        # A comment is only written together with its picture.
        self.assertFalse(TaskComment.objects.exists())

        foreign = self._ticket(self.friend, "BOB")
        self.assertTrue(self._add(foreign.key, "bild.png", png)[1])
        self.profile.assistant_permissions = {"tasks": "read"}
        self.profile.save()
        self.assertTrue(self._add(ticket.key, "bild.png", png)[1])
        self.assertFalse(TicketAttachment.objects.exists())

    def _upload_path(self, key, filename, **arguments):
        text, is_error = self.call("ticket_attachment_add", key=key, filename=filename, **arguments)
        self.assertFalse(is_error, text)
        url = next(line for line in text.splitlines() if line.startswith("http"))
        self.assertIn(f'curl -sS -T "{filename}" "{url}"', text)
        return url.removeprefix("http://testserver")

    def test_files_go_through_a_one_time_upload_address(self):
        from app.models import TaskComment

        ticket = self._ticket(self.user, "LUNORA")
        noise = Image.frombytes("RGB", (300, 300), random.Random(2).randbytes(300 * 300 * 3))
        output = io.BytesIO()
        noise.save(output, "PNG")
        data = output.getvalue()
        self.assertGreater(len(data), 200_000)

        path = self._upload_path(ticket.key, "screenshot.png", comment="So sieht es jetzt aus.")
        self.assertFalse(TicketAttachment.objects.exists())
        self.assertEqual(self.client.get(path).status_code, 405)
        response = self.client.put(path, data=data, content_type="image/png")
        self.assertEqual(response.status_code, 200, response.content)
        attachment = TicketAttachment.objects.get()
        self.assertIn(str(attachment.file_id), response.json()["message"])
        self.assertEqual((attachment.via_assistant, attachment.comment), (True, TaskComment.objects.get()))
        with attachment.file.open("rb") as handle:
            self.assertEqual(handle.read(), data)
        # Once only.
        self.assertEqual(self.client.put(path, data=data, content_type="image/png").status_code, 404)
        self.assertEqual(self.client.put("/mcp/upload/erfunden", data=data).status_code, 404)

        # The same checks as the base64 way, and nothing is left behind.
        path = self._upload_path(ticket.key, "falsch.png", comment="Bleibt nicht stehen.")
        response = self.client.post(path, data=b"<html>kein Bild</html>", content_type="image/png")
        self.assertEqual(response.status_code, 400)
        self.assertEqual((TicketAttachment.objects.count(), TaskComment.objects.count()), (1, 1))
        path = self._upload_path(ticket.key, "spaeter.png")
        self.profile.assistant_permissions = {"tasks": "read"}
        self.profile.save()
        self.assertEqual(self.client.put(path, data=data, content_type="image/png").status_code, 403)
        self.assertEqual(TicketAttachment.objects.count(), 1)

    def test_assistant_deletes_a_wrongly_attached_picture(self):
        from app.models import TicketEvent

        ticket = self._ticket(self.user, "LUNORA")
        self._add(ticket.key, "falsch.png", self._picture((40, 30)))
        attachment = TicketAttachment.objects.get()
        text, is_error = self.call("ticket_attachment_delete", attachment_id=str(attachment.file_id))
        self.assertFalse(is_error, text)
        self.assertIn("falsch.png", text)
        self.assertFalse(TicketAttachment.objects.exists())
        event = TicketEvent.objects.get(task=ticket, field="attachment", old_value="falsch.png")
        self.assertTrue(event.via_assistant)
        self.assertTrue(AuditLogEntry.objects.filter(summary__contains="Ticket-Anhang löschen").exists())
        self.assertTrue(self.call("ticket_attachment_delete", attachment_id=str(attachment.file_id))[1])

        # Someone else's attachment on someone else's ticket, even when shared: not ours to delete.
        foreign = self._ticket(self.friend, "BOB")
        theirs = self._attach(foreign, "bob.png", self._picture((40, 30)))
        TaskShare.objects.create(task=foreign, user=self.user)
        text, is_error = self.call("ticket_attachment_delete", attachment_id=str(theirs.file_id))
        self.assertTrue(is_error)
        self.assertIn("nicht löschen", text)
        self.profile.assistant_permissions = {"tasks": "read"}
        self.profile.save()
        mine = self._attach(ticket, "mein.png", self._picture((40, 30)))
        self.assertTrue(self.call("ticket_attachment_delete", attachment_id=str(mine.file_id))[1])
        self.assertEqual(TicketAttachment.objects.count(), 2)

    def test_endpoint_refuses_requests_above_its_limit(self):
        with patch("app.views.assistant_views.MAX_BODY_BYTES", 100):
            response = self.client.post(
                "/mcp",
                data=json.dumps(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"x": "y" * 200}}
                ),
                content_type="application/json",
                headers={"Authorization": f"Bearer {access_token()}"},
            )
        self.assertEqual(response.status_code, 413)

    def test_large_rotated_and_broken_pictures(self):
        ticket = self._ticket(self.user, "MIRROR")

        def shown_size(attachment):
            block = self._show(attachment)["content"][1]
            self.assertEqual(block["mimeType"], "image/jpeg")
            with Image.open(io.BytesIO(base64.b64decode(block["data"]))) as image:
                return image.size

        self.assertEqual(
            shown_size(self._attach(ticket, "4k.png", self._picture((4000, 2000)))), (2000, 1000)
        )
        exif = Image.Exif()
        exif[0x0112] = 6  # taken with the phone upright
        rotated = self._attach(ticket, "foto.jpg", self._picture((40, 30), "JPEG", exif=exif))
        self.assertEqual(shown_size(rotated), (30, 40))

        too_big = self._attach(ticket, "riesig.png", self._picture((40, 30)))
        TicketAttachment.objects.filter(pk=too_big.pk).update(size=9 * 1024 * 1024)
        too_many_pixels = self._attach(ticket, "breit.png", self._picture((5000, 10)))
        broken = self._attach(ticket, "kaputt.png", self._picture((40, 30))[:60])
        missing = self._attach(ticket, "weg.png", self._picture((40, 30)))
        missing.file.storage.delete(missing.file.name)
        for attachment, reason in (
            (too_big, "größer als"),
            (too_many_pixels, "zu viele Pixel"),
            (broken, "nicht gelesen"),
            (missing, "nicht gelesen"),
        ):
            with self.subTest(attachment.original_name):
                result = self._show(attachment)
                self.assertTrue(result["isError"])
                self.assertIn(reason, result["content"][0]["text"])

    def test_read_only_permission_exposes_board_sprints_projects_and_blocks_writes(self):
        self.profile.assistant_permissions = {"tasks": "read"}
        self.profile.save()
        names = {tool["name"] for tool in self.rpc("tools/list")["tools"]}
        self.assertTrue({"ticket_board_get", "sprints_get", "projects_get"} <= names)
        for write_tool in ("sprint_save", "ticket_sprint", "ticket_archive", "label_create", "ticket_time"):
            self.assertNotIn(write_tool, names)
            _text, is_error = self.call(write_tool)
            self.assertTrue(is_error)


@override_settings(**{**MCP_SETTINGS, "LUNORA_MCP_CLIENT_IDS": ["lunora-mcp", "claude-ai"]})
class AssistantActivityTests(TestCase):
    """LUNORA-12: changing calls are logged, clients are listed and can be disconnected."""

    def setUp(self):
        oidc_backchannel._jwks_cache[ISSUER] = (time.time(), {"k1": SIGNING_KEY.public_key()})
        self.addCleanup(oidc_backchannel._jwks_cache.pop, ISSUER, None)
        self.addCleanup(cache.clear)
        SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": True})
        self.user = get_user_model().objects.create_user(username="ada", password="pw-12345!")
        self.profile = Profile.objects.create(
            user=self.user,
            display_name="Ada",
            oidc_subject="kc-user-1",
            assistant_permissions={"shopping": "write", "tasks": "write"},
        )

    def post(self, name, arguments, *, azp="lunora-mcp"):
        return self.client.post(
            "/mcp",
            data=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }
            ),
            content_type="application/json",
            headers={"Authorization": f"Bearer {access_token(azp=azp)}"},
            REMOTE_ADDR="203.0.113.7",
        )

    def calls(self):
        return list(
            AuditLogEntry.objects.filter(action=AuditLogEntry.ACTION_ASSISTANT_CALL)
            .order_by("id")
            .values_list("actor", "summary", "ip_address")
        )

    def test_changing_calls_are_logged_with_client_tool_keys_and_outcome(self):
        project = TaskList.objects.create(owner=self.user, name="Lunora", key="LUNORA")
        Task.objects.create(user=self.user, title="Protokoll", task_list=project)
        self.assertEqual(self.post("shopping_list_get", {}).status_code, 200)
        self.assertEqual(self.calls(), [], "reading tools are not logged")
        self.post("shopping_list_add", {"items": [{"name": "Geheimer Kuchen"}]})
        self.post("task_set_status", {"key": "LUNORA-1", "status": "in_progress"})
        self.post("task_set_status", {"key": "LUNORA-99", "status": "done"})
        self.post("wish_list_create", {"name": "Geburtstag"})
        self.assertEqual(
            self.calls(),
            [
                (self.user.pk, "lunora-mcp: Auf den Einkaufszettel setzen – erfolgreich", "203.0.113.7"),
                (
                    self.user.pk,
                    f"lunora-mcp: {TOOL_TITLES['task_set_status']} (LUNORA-1) – erfolgreich",
                    "203.0.113.7",
                ),
                (
                    self.user.pk,
                    f"lunora-mcp: {TOOL_TITLES['task_set_status']} (LUNORA-99) – fehlgeschlagen",
                    "203.0.113.7",
                ),
                (self.user.pk, f"lunora-mcp: {TOOL_TITLES['wish_list_create']} – abgelehnt", "203.0.113.7"),
            ],
        )
        # What the assistant typed never reaches the log, only ticket keys do.
        self.assertFalse(AuditLogEntry.objects.filter(summary__contains="Kuchen").exists())

    def test_every_tool_has_a_title_for_the_log(self):
        from app.services.assistant_access import TOOLS

        self.assertTrue(all(tool.get("title") for tool in TOOLS))

    def test_many_ticket_keys_are_shortened(self):
        from app.services.assistant_clients import _ticket_keys

        self.assertEqual(_ticket_keys({"key": " LUNORA-1 "}), "LUNORA-1")
        self.assertEqual(
            _ticket_keys({"keys": [f"LUNORA-{number}" for number in range(1, 8)] + [3]}),
            "LUNORA-1, LUNORA-2, LUNORA-3, LUNORA-4, LUNORA-5 und 2 weitere",
        )
        self.assertEqual(_ticket_keys({"key": ["nope"]}), "")

    def test_clients_are_tracked_per_user(self):
        self.post("shopping_list_get", {})
        self.post("shopping_list_get", {}, azp="claude-ai")
        clients = AssistantClient.objects.filter(user=self.user)
        self.assertEqual(sorted(clients.values_list("client_id", flat=True)), ["claude-ai", "lunora-mcp"])
        client = clients.get(client_id="lunora-mcp")
        stale = timezone.now() - timedelta(hours=2)
        AssistantClient.objects.filter(pk=client.pk).update(last_used_at=stale)
        self.post("shopping_list_get", {})
        client.refresh_from_db()
        self.assertGreater(client.last_used_at, stale)
        self.assertEqual(clients.count(), 2)

    def test_disconnected_client_is_refused_until_allowed_again(self):
        self.post("shopping_list_get", {})
        client = AssistantClient.objects.get(user=self.user)
        self.client.force_login(self.user)
        response = self.client.get("/settings/")
        self.assertContains(response, "Verbundene Assistenten")
        self.assertContains(response, "lunora-mcp")
        self.assertContains(response, "assistant_client_revoke")

        response = self.client.post(
            "/settings/", {"form_name": "assistant_client_revoke", "client_id": client.pk}
        )
        self.assertEqual(response.status_code, 302)
        client.refresh_from_db()
        self.assertIsNotNone(client.revoked_at)
        response = self.post("shopping_list_add", {"items": [{"name": "Milch"}]})
        self.assertEqual(response.status_code, 403)
        self.assertIn("getrennt", response.json()["error"])
        self.assertFalse(ShoppingItem.objects.exists())
        # Another client of the same user is not affected.
        self.assertEqual(self.post("shopping_list_get", {}, azp="claude-ai").status_code, 200)
        self.assertContains(self.client.get("/settings/"), "Wieder zulassen")

        self.client.post("/settings/", {"form_name": "assistant_client_allow", "client_id": client.pk})
        client.refresh_from_db()
        self.assertIsNone(client.revoked_at)
        self.assertEqual(self.post("shopping_list_add", {"items": [{"name": "Milch"}]}).status_code, 200)
        self.assertEqual(
            list(
                AuditLogEntry.objects.filter(
                    action__in=[
                        AuditLogEntry.ACTION_ASSISTANT_REVOKED,
                        AuditLogEntry.ACTION_ASSISTANT_ALLOWED,
                    ]
                )
                .order_by("id")
                .values_list("action", "summary")
            ),
            [
                (AuditLogEntry.ACTION_ASSISTANT_REVOKED, "lunora-mcp"),
                (AuditLogEntry.ACTION_ASSISTANT_ALLOWED, "lunora-mcp"),
            ],
        )

    def test_other_users_clients_cannot_be_touched(self):
        stranger = get_user_model().objects.create_user(username="mallory", password="pw-12345!")
        Profile.objects.create(user=stranger, display_name="Mallory")
        foreign = AssistantClient.objects.create(
            user=stranger, client_id="claude-ai", last_used_at=timezone.now()
        )
        AuditLogEntry.objects.create(
            actor=stranger,
            action=AuditLogEntry.ACTION_ASSISTANT_CALL,
            summary="Claude: Fremdprojekt – erfolgreich",
        )
        self.client.force_login(self.user)
        self.client.post("/settings/", {"form_name": "assistant_client_revoke", "client_id": foreign.pk})
        foreign.refresh_from_db()
        self.assertIsNone(foreign.revoked_at)
        response = self.client.get("/settings/")
        self.assertNotContains(response, "Fremdprojekt")
        self.assertContains(response, "Noch hat kein Assistent auf Lunora zugegriffen.")

    def test_settings_show_the_latest_changes(self):
        self.post("shopping_list_add", {"items": [{"name": "Milch"}]}, azp="claude-ai")
        self.client.force_login(self.user)
        response = self.client.get("/settings/")
        self.assertContains(response, "Claude: Auf den Einkaufszettel setzen – erfolgreich")
        self.assertContains(response, "claude-ai ·")
        activity = response.context["assistant_activity"]
        self.assertEqual([client["label"] for client in activity["clients"]], ["Claude"])
        self.assertEqual(len(activity["calls"]), 1)

    def test_admin_audit_log_has_an_assistant_filter(self):
        self.post("shopping_list_add", {"items": [{"name": "Milch"}]})
        admin = get_user_model().objects.create_superuser(
            username="root", password="pw-12345!", email="r@x.test"
        )
        Profile.objects.create(user=admin, display_name="Root")
        self.client.force_login(admin)
        response = self.client.get("/administration/?audit=assistants")
        self.assertContains(response, "Änderung durch KI-Assistent")

    def test_clients_are_part_of_the_data_export(self):
        from app.services.data_export import _account

        self.post("shopping_list_get", {})
        exported = _account(self.user, None)["profile"]["assistant_clients"]
        self.assertEqual([row["client_id"] for row in exported], ["lunora-mcp"])


class SeedAssistantActivityTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="ada", email="ada@example.test", password="pw"
        )
        Profile.objects.create(user=self.user, display_name="Ada")

    def run_command(self, *args):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("seed_assistant_activity", *args, stdout=out)
        return out.getvalue()

    def test_refused_outside_test_instances(self):
        from django.core.management import CommandError

        with self.settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.smtp.EmailBackend"}}):
            with self.assertRaises(CommandError):
                self.run_command("ada")
        self.assertFalse(AssistantClient.objects.exists())

    @override_settings(MAILERS={"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}})
    def test_seeds_and_clears_only_demo_entries(self):
        real = AssistantClient.objects.create(
            user=self.user, client_id="claude-ai", last_used_at=timezone.now()
        )
        AuditLogEntry.objects.create(
            actor=self.user, action=AuditLogEntry.ACTION_ASSISTANT_CALL, summary="Claude: echt – erfolgreich"
        )
        self.run_command("ADA@example.test")
        self.run_command("ada")  # twice: replaces, doesn't double
        self.assertEqual(AssistantClient.objects.filter(client_id__startswith="demo-").count(), 2)
        self.client.force_login(self.user)
        with self.settings(**MCP_SETTINGS):
            SystemSettings.objects.update_or_create(pk=1, defaults={"assistant_access_enabled": True})
            response = self.client.get("/settings/")
        self.assertContains(response, "Wieder zulassen")
        self.assertContains(response, "(LUNORA-12, LUNORA-13) – erfolgreich")
        self.run_command("ada", "--clear")
        self.assertEqual(list(AssistantClient.objects.all()), [real])
        self.assertEqual(
            list(
                AuditLogEntry.objects.filter(action__startswith="assistant_").values_list(
                    "summary", flat=True
                )
            ),
            ["Claude: echt – erfolgreich"],
        )
