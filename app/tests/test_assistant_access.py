import base64
import json
import time
from decimal import Decimal
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from app.models import (
    Profile,
    ShoppingItem,
    ShoppingListShare,
    SystemSettings,
    WishList,
    WishListItem,
    WishListReservation,
    WishListShare,
)
from app.services import oidc_backchannel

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

        defaults = {"shopping": "write", "wishlist": "none"}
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
            "/settings/", {"form_name": "assistant_permissions", "shopping": "read", "wishlist": "write"}
        )
        self.assertEqual(response.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assistant_permissions, {"shopping": "read", "wishlist": "write"})
        self.client.post(
            "/settings/", {"form_name": "assistant_permissions", "shopping": "everything", "wishlist": "none"}
        )
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assistant_permissions, {"shopping": "read", "wishlist": "write"})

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

    def call(self, name, **arguments):
        result = self.rpc("tools/call", {"name": name, "arguments": arguments})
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
