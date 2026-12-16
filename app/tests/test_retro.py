import json
import zipfile
from datetime import timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from app.models import Note, RetroAction, RetroBoard, RetroCard, RetroVote, SystemSettings, Task
from app.services.data_export import write_user_export
from app.services.retro import accessible_retros, create_retro, next_title


class RetroTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            username="lea@example.com", email="lea@example.com", password="pw"
        )
        self.other = User.objects.create_user(
            username="tom@example.com", email="tom@example.com", password="pw"
        )
        self.board = create_retro(self.owner, "Sprint 47", "start_stop")
        self.start, self.stop, self.keep = self.board.columns.all()
        self.url = f"/tools/retro/{self.board.pk}/"
        self.join_url = f"/retro/join/{self.board.join_token}/"
        self.client.force_login(self.owner)
        self.guest = Client()

    def post(self, form_name, client=None, **data):
        return (client or self.client).post(self.url, {"form_name": form_name, **data})

    def join_guest(self, name="Kim", client=None):
        client = client or self.guest
        response = client.post(self.join_url, {"name": name})
        self.assertRedirects(response, self.url)
        return self.board.participants.get(guest_name__startswith=name, pk__in=self._new_ids())

    def _new_ids(self):
        return self.board.participants.order_by("-id").values_list("id", flat=True)[:1]

    def set_phase(self, phase):
        self.post("retro_phase", phase=phase)
        self.board.refresh_from_db()

    def test_new_retro_gets_template_columns_and_owner_participant(self):
        response = self.client.post(
            "/tools/retro/", {"form_name": "retro_create", "title": " Q4 ", "template": "four_l"}
        )
        board = RetroBoard.objects.get(title="Q4")
        self.assertRedirects(response, f"/tools/retro/{board.pk}/")
        self.assertEqual(
            list(board.columns.values_list("title", flat=True)),
            ["Gemocht", "Gelernt", "Gefehlt", "Gewünscht"],
        )
        self.assertEqual(board.participants.get().user, self.owner)
        self.assertContains(self.client.get("/tools/retro/"), "Q4")

    def test_retro_list_filters_by_status_and_owner(self):
        done = create_retro(self.owner, "Sprint 46", "start_stop")
        done.phase = RetroBoard.PHASE_DONE
        done.save()
        joined = create_retro(self.other, "Fremde Retro", "blank")
        self.client.get(f"/retro/join/{joined.join_token}/")

        def titles(status=""):
            response = self.client.get("/tools/retro/", {"status": status} if status else {})
            return sorted(board["title"] for board in response.context["boards"])

        self.assertEqual(titles(), ["Fremde Retro", "Sprint 46", "Sprint 47"])
        self.assertEqual(titles("open"), ["Fremde Retro", "Sprint 47"])
        self.assertEqual(titles("done"), ["Sprint 46"])
        self.assertEqual(titles("others"), ["Fremde Retro"])
        self.assertEqual(titles("nonsense"), ["Fremde Retro", "Sprint 46", "Sprint 47"])
        counts = {
            option["key"]: option["count"]
            for option in self.client.get("/tools/retro/").context["status_filters"]
        }
        self.assertEqual(counts, {"": 3, "open": 2, "done": 1, "others": 1})

        joined.phase = RetroBoard.PHASE_DONE
        joined.save()
        done.delete()
        self.assertContains(self.client.get("/tools/retro/?status=done"), "Fremde Retro")
        self.board.delete()
        self.assertContains(self.client.get("/tools/retro/?status=open"), "Keine Retros in diesem Filter")

    def test_guests_join_by_link_with_unique_names_and_others_need_it(self):
        anonymous = Client()
        self.assertRedirects(
            anonymous.get(self.url), f"/login/?next={self.url}", fetch_redirect_response=False
        )
        response = self.guest.get(self.join_url)
        self.assertContains(response, "Wie sollen dich die anderen nennen?")
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
        self.join_guest("Kim")
        self.join_guest("Kim", client=Client())
        self.assertEqual(
            sorted(self.board.participants.exclude(guest_name="").values_list("guest_name", flat=True)),
            ["Kim", "Kim (2)"],
        )
        self.assertContains(self.guest.get(self.url), "Sprint 47")

        stranger = Client()
        stranger.force_login(self.other)
        self.assertEqual(stranger.get(self.url).status_code, 404)
        self.assertRedirects(stranger.get(self.join_url), self.url, fetch_redirect_response=False)
        self.assertTrue(self.board.participants.filter(user=self.other).exists())
        self.assertContains(stranger.get("/tools/retro/"), "Sprint 47")

    def test_disabled_or_renewed_link_stops_working(self):
        self.post("retro_link_renew")
        self.assertEqual(self.guest.get(self.join_url).status_code, 404)
        self.board.refresh_from_db()
        self.board.join_enabled = False
        self.board.save()
        self.assertEqual(self.guest.get(f"/retro/join/{self.board.join_token}/").status_code, 404)

    def test_hidden_cards_stay_server_side_until_collecting_ends(self):
        self.join_guest()
        self.post("retro_card_add", client=self.guest, column_id=self.start.pk, text="Geheime Idee")
        self.assertEqual(RetroCard.objects.get().text, "Geheime Idee")
        page = self.client.get(self.url)
        self.assertNotContains(page, "Geheime Idee")
        self.assertContains(page, "verdeckt")
        self.assertContains(self.guest.get(self.url), "Geheime Idee")
        self.set_phase("group")
        self.assertContains(self.client.get(self.url), "Geheime Idee")

    def test_card_limit_counts_across_columns(self):
        self.board.max_cards = 2
        self.board.save()
        for column, text in [(self.start, "Eins"), (self.stop, "Zwei"), (self.keep, "Drei")]:
            self.post("retro_card_add", column_id=column.pk, text=text)
        self.assertEqual(sorted(RetroCard.objects.values_list("text", flat=True)), ["Eins", "Zwei"])

    def test_only_the_owner_changes_phase_and_settings(self):
        self.join_guest()
        self.assertEqual(self.post("retro_phase", client=self.guest, phase="vote").status_code, 404)
        self.assertEqual(self.post("retro_settings", client=self.guest, title="X").status_code, 404)
        self.assertNotContains(self.guest.get(self.url), "retro-settings-dialog")
        self.post(
            "retro_settings",
            title="Neu",
            max_cards=0,
            votes_per_person=3,
            votes_per_card=9,
            timer_minutes=10,
            hide_cards="on",
            join_enabled="on",
        )
        self.board.refresh_from_db()
        self.assertEqual((self.board.title, self.board.max_cards, self.board.votes_per_card), ("Neu", 0, 3))
        self.assertFalse(self.board.anonymous)

    def test_votes_respect_limits_and_stay_hidden_until_discussion(self):
        self.board.votes_per_person, self.board.votes_per_card = 3, 2
        self.board.save()
        guest = self.join_guest()
        self.post("retro_card_add", column_id=self.start.pk, text="A")
        self.post("retro_card_add", column_id=self.stop.pk, text="B")
        first, second = RetroCard.objects.order_by("id")
        self.set_phase("vote")
        for _ in range(3):
            self.post("retro_vote", client=self.guest, card_id=first.pk)
        self.post("retro_vote", client=self.guest, card_id=second.pk)
        self.post("retro_vote", client=self.guest, card_id=second.pk)
        self.assertEqual(first.votes.count(), 2)
        self.assertEqual(second.votes.count(), 1)
        self.post("retro_vote", client=self.guest, card_id=first.pk, direction="down")
        self.assertEqual(guest.votes.count(), 2)

        board_context = self.client.get(self.url).context
        self.assertIsNone(board_context["columns"][0]["cards"][0]["votes"])
        self.set_phase("discuss")
        self.assertEqual(self.client.get(self.url).context["columns"][0]["cards"][0]["votes"], 1)

    def test_hovering_votes_names_voters_unless_hidden_or_anonymous(self):
        self.board.anonymous = False
        self.board.save()
        self.join_guest()
        self.post("retro_card_add", column_id=self.start.pk, text="A")
        card = RetroCard.objects.get()
        self.set_phase("vote")
        self.post("retro_vote", card_id=card.pk)
        self.post("retro_vote", client=self.guest, card_id=card.pk)
        self.post("retro_vote", client=self.guest, card_id=card.pk)
        self.assertEqual(self.client.get(self.url).context["columns"][0]["cards"][0]["voters"], "")

        self.set_phase("discuss")
        voters = self.client.get(self.url).context["columns"][0]["cards"][0]["voters"]
        self.assertIn("Kim ×2", voters)
        self.assertEqual(voters.count(","), 1)
        self.assertContains(self.client.get(self.url), f'title="{voters}"')

        self.board.anonymous = True
        self.board.save()
        self.assertEqual(self.client.get(self.url).context["columns"][0]["cards"][0]["voters"], "")

    def test_grouping_moves_votes_to_the_top_card_and_ungrouping_splits_again(self):
        self.post("retro_card_add", column_id=self.start.pk, text="A")
        self.post("retro_card_add", column_id=self.start.pk, text="B")
        first, second = RetroCard.objects.order_by("id")
        participant = self.board.participants.get()
        RetroVote.objects.create(card=second, participant=participant)
        self.post("retro_group", card_id=second.pk, target_id=first.pk)
        second.refresh_from_db()
        self.assertIsNone(second.group)  # Only while grouping.
        self.set_phase("group")
        self.post("retro_group", card_id=second.pk, target_id=first.pk)
        second.refresh_from_db()
        self.assertEqual(second.group, first)
        self.assertEqual(first.votes.count(), 1)
        self.post("retro_ungroup", card_id=first.pk)
        second.refresh_from_db()
        self.assertIsNone(second.group)
        self.assertEqual(second.votes.count(), 1)

    def test_cards_change_only_while_collecting_and_hidden_cards_stay_untouchable(self):
        self.join_guest()
        self.post("retro_card_add", client=self.guest, column_id=self.start.pk, text="Gast")
        self.post("retro_card_add", column_id=self.start.pk, text="Eigene")
        guest_card, own_card = RetroCard.objects.order_by("id")
        # Hidden while collecting: the owner can neither overwrite nor delete it unseen.
        self.assertEqual(self.post("retro_card_edit", card_id=guest_card.pk, text="X").status_code, 404)
        self.assertEqual(self.post("retro_card_delete", card_id=guest_card.pk).status_code, 404)
        self.board.hide_cards = False
        self.board.save()
        self.post("retro_card_edit", card_id=guest_card.pk, text="Moderiert")
        guest_card.refresh_from_db()
        self.assertEqual(guest_card.text, "Moderiert")

        self.set_phase("vote")
        self.post("retro_card_edit", card_id=own_card.pk, text="Nachträglich")
        self.post("retro_card_delete", client=self.guest, card_id=guest_card.pk)
        own_card.refresh_from_db()
        self.assertEqual(own_card.text, "Eigene")
        self.assertTrue(RetroCard.objects.filter(pk=guest_card.pk).exists())

    def test_ungrouping_only_while_grouping(self):
        self.post("retro_card_add", column_id=self.start.pk, text="A")
        self.post("retro_card_add", column_id=self.start.pk, text="B")
        first, second = RetroCard.objects.order_by("id")
        self.set_phase("group")
        self.post("retro_group", card_id=second.pk, target_id=first.pk)
        self.set_phase("discuss")
        self.post("retro_ungroup", card_id=first.pk)
        second.refresh_from_db()
        self.assertEqual(second.group, first)

    def test_new_retro_follows_up_on_own_last_retro_and_reviews_its_actions(self):
        old_action = RetroAction.objects.create(board=self.board, title="Daily kürzen")
        task = Task.objects.create(user=self.other, title="Doku")
        task_action = RetroAction.objects.create(board=self.board, title="Doku", task=task)
        foreign = create_retro(self.other, "Fremd", "blank")
        page = self.client.get("/tools/retro/")
        self.assertEqual([choice["id"] for choice in page.context["previous_choices"]], [self.board.pk])

        # Someone else's retro can't be picked; the own one can.
        self.client.post(
            "/tools/retro/",
            {"form_name": "retro_create", "title": "Fremd-Folge", "previous_id": foreign.pk},
        )
        self.assertIsNone(RetroBoard.objects.get(title="Fremd-Folge").previous)
        self.client.post(
            "/tools/retro/",
            {"form_name": "retro_create", "title": "Sprint 48", "previous_id": self.board.pk},
        )
        follow_up = RetroBoard.objects.get(title="Sprint 48")
        self.assertEqual(follow_up.previous, self.board)

        # A guest of the new retro sees the old actions while collecting and ticks them off.
        url = f"/tools/retro/{follow_up.pk}/"
        guest = Client()
        guest.post(f"/retro/join/{follow_up.join_token}/", {"name": "Kim"})
        self.assertContains(guest.get(url), "Daily kürzen")
        guest.post(url, {"form_name": "retro_action_done", "action_id": old_action.pk, "done": "1"})
        old_action.refresh_from_db()
        self.assertTrue(old_action.done)
        # A task's state wins and can't be overridden from the retro.
        guest.post(url, {"form_name": "retro_action_done", "action_id": task_action.pk, "done": "1"})
        task_action.refresh_from_db()
        self.assertFalse(task_action.done)
        task.is_done = True
        task.save()
        previous = {item["id"]: item["done"] for item in guest.get(url).context["previous_actions"]}
        self.assertEqual(previous, {old_action.pk: True, task_action.pk: True})

        # Unrelated boards' actions stay out of reach, and the panel leaves after collecting.
        stranger = RetroAction.objects.create(board=foreign, title="X")
        response = guest.post(url, {"form_name": "retro_action_done", "action_id": stranger.pk, "done": "1"})
        self.assertEqual(response.status_code, 404)
        self.client.post(url, {"form_name": "retro_phase", "phase": "group"})
        self.assertIsNone(guest.get(url).context["previous_actions"])

    def test_moving_on_from_a_presented_topic_ticks_it_off_and_owner_can_untick(self):
        self.join_guest()
        self.post("retro_card_add", column_id=self.start.pk, text="A")
        self.post("retro_card_add", column_id=self.start.pk, text="B")
        first, second = RetroCard.objects.order_by("id")
        self.set_phase("group")
        self.post("retro_group", card_id=second.pk, target_id=first.pk)
        self.post("retro_discussed", card_id=first.pk, discussed="1")
        first.refresh_from_db()
        self.assertFalse(first.discussed)  # Only while discussing.

        self.set_phase("discuss")
        self.post("retro_present", card_id=first.pk)
        first.refresh_from_db()
        self.assertFalse(first.discussed)  # Not until moving on.
        self.post("retro_present", card_id="")
        first.refresh_from_db()
        self.assertTrue(first.discussed)
        context = self.guest.get(self.url).context
        self.assertEqual((context["discussed_count"], context["topic_count"]), (1, 1))

        # Ticking a grouped card means its group; guests can't tick at all.
        self.post("retro_discussed", card_id=second.pk, discussed="0")
        first.refresh_from_db()
        self.assertFalse(first.discussed)
        response = self.post("retro_discussed", client=self.guest, card_id=first.pk, discussed="1")
        self.assertEqual(response.status_code, 404)

    def test_owner_renames_moves_inserts_and_deletes_columns(self):
        def titles():
            return list(self.board.columns.values_list("title", "tone"))

        self.post("retro_column_edit", column_id=self.keep.pk, title=" Weiter so ", tone="blue")
        self.post("retro_column_edit", column_id=self.stop.pk, title="Halt", tone="pink")  # Unknown tone.
        self.post("retro_column_move", column_id=self.keep.pk, direction="left")
        self.post("retro_column_move", column_id=self.start.pk, direction="left")  # Already first.
        self.post("retro_column_add", column_id=self.start.pk, title="Fragen", tone="violet")
        self.assertEqual(
            titles(), [("Start", "green"), ("Fragen", "violet"), ("Weiter so", "blue"), ("Halt", "sand")]
        )
        self.assertEqual(list(self.board.columns.values_list("position", flat=True)), [0, 1, 2, 3])

        self.join_guest()
        self.post("retro_card_add", client=self.guest, column_id=self.stop.pk, text="Weg damit")
        for form_name in (
            "retro_column_add",
            "retro_column_edit",
            "retro_column_move",
            "retro_column_delete",
        ):
            response = self.post(form_name, client=self.guest, column_id=self.start.pk, title="X")
            self.assertEqual(response.status_code, 404)
        self.post("retro_column_delete", column_id=self.stop.pk)
        self.assertFalse(RetroCard.objects.exists())

        for title in ("E", "F", "G", "H"):  # H is one too many.
            self.post("retro_column_add", column_id=self.start.pk, title=title)
        self.assertEqual(self.board.columns.count(), 6)  # MAX_COLUMNS
        for column in list(self.board.columns.all())[1:]:
            self.post("retro_column_delete", column_id=column.pk)
        self.post("retro_column_delete", column_id=self.start.pk)
        self.assertEqual(titles(), [("Start", "green")])
        self.assertContains(self.client.get(self.url), "Spalte „Start“ bearbeiten")
        self.assertNotContains(self.guest.get(self.url), "Spalte „Start“ bearbeiten")

    def test_follow_up_retro_copies_columns_and_settings_but_not_content(self):
        self.post("retro_column_edit", column_id=self.keep.pk, title="Weiter so", tone="blue")
        self.board.max_cards, self.board.anonymous, self.board.phase = 9, False, RetroBoard.PHASE_DONE
        self.board.save()
        self.join_guest()
        self.post("retro_card_add", client=self.guest, column_id=self.start.pk, text="Karte")
        RetroAction.objects.create(board=self.board, title="Daily kürzen")
        self.assertContains(self.client.get(self.url), 'value="Sprint 48"')
        self.assertEqual(self.post("retro_duplicate", client=self.guest).status_code, 404)

        response = self.post("retro_duplicate", title="")  # Empty: the suggested title.
        copy = RetroBoard.objects.get(title="Sprint 48")
        self.assertRedirects(response, f"/tools/retro/{copy.pk}/")
        self.assertEqual(
            list(copy.columns.values_list("title", "tone", "position")),
            [("Start", "green", 0), ("Stop", "red", 1), ("Weiter so", "blue", 2)],
        )
        self.assertEqual((copy.max_cards, copy.anonymous, copy.phase), (9, False, RetroBoard.PHASE_COLLECT))
        self.assertEqual(copy.previous, self.board)
        self.assertNotEqual(copy.join_token, self.board.join_token)
        self.assertEqual(list(copy.participants.values_list("user", flat=True)), [self.owner.pk])
        self.assertFalse(copy.cards.exists() or copy.actions.exists())
        self.assertContains(self.client.get(f"/tools/retro/{copy.pk}/"), "Daily kürzen")

    def test_closing_rating_shows_totals_only_after_rating_yourself(self):
        guest = self.join_guest()
        self.post("retro_rate", client=self.guest, score="4")
        guest.refresh_from_db()
        self.assertIsNone(guest.rating)  # Only at the end.

        self.set_phase("done")
        for score in ("0", "6", "x"):
            self.post("retro_rate", client=self.guest, score=score)
        guest.refresh_from_db()
        self.assertIsNone(guest.rating)
        self.post("retro_rate", client=self.guest, score="4")
        self.post("retro_rate", client=self.guest, score="2")  # Changing one's mind.
        guest.refresh_from_db()
        self.assertEqual(guest.rating, 2)

        rating = self.client.get(self.url).context["rating"]
        self.assertEqual((rating["shown"], rating["count"], rating["average"]), (False, 1, None))
        self.assertEqual({option["count"] for option in rating["options"]}, {None})
        self.post("retro_rate", score="5")
        rating = self.client.get(self.url).context["rating"]
        self.assertEqual((rating["mine"], rating["average"]), (5, 3.5))
        self.assertEqual([option["count"] for option in rating["options"]], [0, 1, 0, 0, 1])
        self.assertContains(self.guest.get(self.url), "Ø 3,5")

        buffer = BytesIO()
        write_user_export(self.owner, buffer)
        exported = json.loads(zipfile.ZipFile(buffer).read("retros.json"))[0]["rating"]
        self.assertEqual((exported["count"], exported["average"]), (2, 3.5))
        self.post("retro_note")
        self.assertIn("Ø 3,5 von 5", Note.objects.get().plain_text)

    def test_next_title_bumps_the_last_number(self):
        self.assertEqual(next_title("Sprint 09 Retro"), "Sprint 10 Retro")
        self.assertEqual(next_title("Q4 Team 7"), "Q4 Team 8")
        self.assertEqual(next_title("Teamretro"), "Teamretro (Kopie)")

    def test_owner_removes_participants_who_keep_their_cards_but_lose_votes(self):
        kim = self.join_guest("Kim")
        other_guest = Client()
        tom = self.join_guest("Tom", client=other_guest)
        member_client = Client()
        member_client.force_login(self.other)
        member_client.get(self.join_url)
        member = self.board.participants.get(user=self.other)
        owner = self.board.participants.get(user=self.owner)
        self.post("retro_card_add", client=self.guest, column_id=self.start.pk, text="Von Kim")
        card = RetroCard.objects.get()
        RetroVote.objects.create(card=card, participant=kim)
        self.assertContains(self.client.get(self.url), f'name="participant_id" value="{kim.pk}"')
        self.assertNotContains(self.client.get(self.url), f'name="participant_id" value="{owner.pk}"')

        response = self.post("retro_participants_remove", client=other_guest, participant_id=[kim.pk])
        self.assertEqual(response.status_code, 404)
        self.client.post(
            self.url,
            {"form_name": "retro_participants_remove", "participant_id": [kim.pk, member.pk, owner.pk, "x"]},
        )
        self.assertEqual(set(self.board.participants.all()), {owner, tom})
        card.refresh_from_db()
        self.assertIsNone(card.author)
        self.assertFalse(RetroVote.objects.exists())
        # Both lose access; a guest is sent to sign in, a Lunora user gets a 404.
        self.assertRedirects(
            self.guest.get(self.url), f"/login/?next={self.url}", fetch_redirect_response=False
        )
        self.assertEqual(member_client.get(self.url).status_code, 404)

    def test_owner_hands_moderation_to_a_lunora_user_but_not_a_guest(self):
        older = create_retro(self.owner, "Sprint 46", "start_stop")
        self.board.previous = older
        self.board.save()
        guest = self.join_guest()
        member_client = Client()
        member_client.force_login(self.other)
        member_client.get(self.join_url)
        member = self.board.participants.get(user=self.other)
        candidates = self.client.get(self.url).context["handover_candidates"]
        self.assertEqual([item["id"] for item in candidates], [member.pk])

        self.post("retro_hand_over", participant_id=guest.pk)
        self.board.refresh_from_db()
        self.assertEqual(self.board.owner, self.owner)
        self.assertEqual(
            self.post("retro_hand_over", client=member_client, participant_id=member.pk).status_code, 404
        )

        self.post("retro_hand_over", participant_id=member.pk)
        self.board.refresh_from_db()
        self.assertEqual(self.board.owner, self.other)
        # The old owner now just takes part; the new one steers, settings included.
        self.assertTrue(self.board.participants.filter(user=self.owner).exists())
        self.assertEqual(self.post("retro_phase", phase="vote").status_code, 404)
        self.assertNotContains(self.client.get(self.url), "retro-settings-dialog")
        member_client.post(
            self.url,
            {
                "form_name": "retro_settings",
                "title": "Übernommen",
                "max_cards": 5,
                "votes_per_person": 5,
                "votes_per_card": 3,
                "timer_minutes": 5,
                "previous": older.pk,  # The old owner's retro stays a valid choice.
            },
        )
        self.board.refresh_from_db()
        self.assertEqual((self.board.title, self.board.previous), ("Übernommen", older))
        self.assertIn(self.board, accessible_retros(self.other))

    def test_owner_adds_a_minute_to_the_timer_up_to_an_hour(self):
        self.join_guest()
        self.post("retro_timer_extend")
        self.board.refresh_from_db()
        self.assertIsNone(self.board.timer_ends_at)  # Nothing to extend.

        self.post("retro_timer_start")
        self.board.refresh_from_db()
        started = self.board.timer_ends_at
        self.assertContains(self.client.get(self.url), "Timer um eine Minute verlängern")
        self.assertNotContains(self.guest.get(self.url), "Timer um eine Minute verlängern")
        self.assertEqual(self.post("retro_timer_extend", client=self.guest).status_code, 404)
        self.post("retro_timer_extend")
        self.board.refresh_from_db()
        self.assertEqual(self.board.timer_ends_at - started, timedelta(minutes=1))

        # A timer that ran out starts again from now; nothing goes past an hour from now.
        self.board.timer_ends_at = timezone.now() - timedelta(minutes=5)
        self.board.save()
        self.post("retro_timer_extend")
        self.board.refresh_from_db()
        self.assertAlmostEqual((self.board.timer_ends_at - timezone.now()).total_seconds(), 60, delta=5)
        self.board.timer_ends_at = timezone.now() + timedelta(minutes=60)
        self.board.save()
        self.post("retro_timer_extend")
        self.board.refresh_from_db()
        self.assertLessEqual(self.board.timer_ends_at, timezone.now() + timedelta(minutes=60))

    def test_presented_card_shows_for_everyone_and_owner_clears_it(self):
        self.join_guest()
        self.post("retro_card_add", column_id=self.start.pk, text="Thema")
        card = RetroCard.objects.get()
        self.post("retro_present", card_id=card.pk)
        self.board.refresh_from_db()
        self.assertIsNone(self.board.presented_card)  # Only while discussing.
        self.set_phase("discuss")
        self.post("retro_present", card_id=card.pk)
        self.assertContains(self.guest.get(self.url), "data-retro-present")
        self.post("retro_present", card_id="")
        self.assertNotContains(self.guest.get(self.url), "data-retro-present")

    def test_actions_become_tasks_only_for_lunora_users(self):
        guest = self.join_guest()
        self.set_phase("discuss")
        self.post("retro_action_add", client=self.guest, title="Tests schreiben", assignee_id=guest.pk)
        self.post("retro_action_add", title="Deploy prüfen", description="Logs\r\nund   Metriken")
        guest_action, open_action = self.board.actions.order_by("id")
        self.post("retro_action_task", client=self.guest, action_id=guest_action.pk)
        self.post("retro_action_task", action_id=guest_action.pk)
        self.assertFalse(Task.objects.exists())
        self.post("retro_action_task", action_id=open_action.pk)
        task = Task.objects.get()
        self.assertEqual(
            (task.user, task.title, task.description), (self.owner, "Deploy prüfen", "Logs\nund Metriken")
        )
        open_action.refresh_from_db()
        self.assertEqual(open_action.task, task)

    def test_actions_have_title_description_and_can_be_reassigned(self):
        guest = self.join_guest()
        self.set_phase("discuss")
        self.post("retro_action_add", title="  ", description="ohne Titel")
        self.assertFalse(self.board.actions.exists())
        self.post("retro_action_add", client=self.guest, title="Retro-Termin", description="Jeden Freitag")
        action = self.board.actions.get()
        self.assertIsNone(action.assignee)

        self.post(
            "retro_action_edit",
            action_id=action.pk,
            title="Retro-Termin festlegen",
            description="Freitags\n10 Uhr",
            assignee_id=guest.pk,
        )
        action.refresh_from_db()
        self.assertEqual(
            (action.title, action.description, action.assignee),
            ("Retro-Termin festlegen", "Freitags\n10 Uhr", guest),
        )
        page = self.client.get(self.url)
        self.assertContains(page, "Freitags<br>10 Uhr")
        self.assertContains(page, "Kim")

        other_board = create_retro(self.other, "Fremd", "start_stop")
        self.post(
            "retro_action_edit", action_id=action.pk, title="X", assignee_id=other_board.participants.get().pk
        )
        action.refresh_from_db()
        self.assertIsNone(action.assignee)

    def test_authors_show_from_grouping_on_unless_anonymous(self):
        self.board.anonymous, self.board.hide_cards = False, False
        self.board.save()
        self.join_guest()
        self.post("retro_card_add", client=self.guest, column_id=self.start.pk, text="A")
        self.post("retro_card_add", column_id=self.start.pk, text="B")
        first, second = RetroCard.objects.order_by("id")

        def authors():
            return [card["author"] for card in self.client.get(self.url).context["columns"][0]["cards"]]

        self.assertEqual(authors(), ["", ""])
        self.set_phase("group")
        self.assertEqual(authors(), ["Kim", "lea@example.com"])
        self.post("retro_group", card_id=second.pk, target_id=first.pk)
        card = self.client.get(self.url).context["columns"][0]["cards"][0]
        self.assertEqual((card["author"], card["children"][0]["author"]), ("Kim", "lea@example.com"))
        self.assertContains(
            self.client.get(self.url), '<span class="retro-card-author">lea@example.com</span>'
        )

        self.board.anonymous = True
        self.board.save()
        self.assertEqual(authors(), [""])

    def test_summary_saves_a_note(self):
        self.post("retro_card_add", column_id=self.start.pk, text="Pairing")
        self.set_phase("done")
        response = self.post("retro_note")
        note = Note.objects.get()
        self.assertRedirects(response, f"/notes/{note.pk}/", fetch_redirect_response=False)
        self.assertIn("Pairing", note.plain_text)

    def test_version_endpoint_and_feature_flag(self):
        version = self.client.get(f"{self.url}?version=1").json()["version"]
        self.post("retro_card_add", column_id=self.start.pk, text="A")
        self.assertNotEqual(self.client.get(f"{self.url}?version=1").json()["version"], version)
        settings = SystemSettings.objects.get_or_create(pk=1)[0]
        settings.tools_enabled = False
        settings.save()
        self.assertEqual(self.client.get(f"{self.url}?version=1").status_code, 503)
        self.assertEqual(self.guest.get(self.join_url).status_code, 503)

    def test_joining_is_throttled_per_address(self):
        for _ in range(30):
            Client().post(self.join_url, {"name": "Bot"})
        response = Client().post(self.join_url, {"name": "Bot"})
        self.assertContains(response, "Zu viele Versuche")
        self.assertEqual(self.board.participants.filter(guest_name__startswith="Bot").count(), 30)

    def test_export_holds_own_retros_without_the_token(self):
        self.post("retro_card_add", column_id=self.start.pk, text="Exportiert")
        buffer = BytesIO()
        write_user_export(self.owner, buffer)
        archive = zipfile.ZipFile(buffer)
        content = archive.read("retros.json").decode()
        self.assertIn("Exportiert", content)
        self.assertNotIn(self.board.join_token, content)
        self.assertEqual(json.loads(content)[0]["title"], "Sprint 47")


class RetroCanvasModelTests(TestCase):
    """LUNORA-105: canvas mode, card positions, template zones, duplicate and export."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username="lea", email="lea@example.com", password="secret-12345"
        )
        self.other = User.objects.create_user(
            username="ben", email="ben@example.com", password="secret-12345"
        )

    def test_create_canvas_board_clamps_positions_derives_zones_duplicates_and_exports(self):
        from app.services.retro import (
            CANVAS_CARD_HEIGHT,
            CANVAS_CARD_WIDTH,
            CANVAS_HEIGHT,
            CANVAS_WIDTH,
            add_card,
            clamp_canvas_position,
            duplicate_retro,
            move_card,
            set_card_tone,
            set_phase,
        )

        board = create_retro(
            self.owner,
            "Sprint 12 Segelboot",
            "",
            mode=RetroBoard.MODE_CANVAS,
            canvas_template=RetroBoard.CANVAS_SAILBOAT,
        )
        self.assertEqual(board.mode, RetroBoard.MODE_CANVAS)
        self.assertEqual(board.canvas_template, RetroBoard.CANVAS_SAILBOAT)
        self.assertEqual(
            list(board.columns.values_list("title", flat=True)),
            ["Rückenwind", "Insel / Ziel", "Anker", "Riffe / Risiken"],
        )

        # Coordinates clamp to the valid canvas area.
        self.assertEqual(clamp_canvas_position(-50, 9999), (0, CANVAS_HEIGHT - CANVAS_CARD_HEIGHT))
        self.assertEqual(clamp_canvas_position(9999, -10), (CANVAS_WIDTH - CANVAS_CARD_WIDTH, 0))

        owner_p = board.participants.get(user=self.owner)
        # Adding a card in bottom-right derives "Riffe / Risiken" zone and clamps out-of-bounds coords.
        error = add_card(board, owner_p, None, "API-Timeout", pos_x=9999, pos_y=9999, tone="red")
        self.assertIsNone(error)
        card = board.cards.get()
        self.assertEqual(
            (card.pos_x, card.pos_y, card.tone, card.column.title),
            (CANVAS_WIDTH - CANVAS_CARD_WIDTH, CANVAS_HEIGHT - CANVAS_CARD_HEIGHT, "red", "Riffe / Risiken"),
        )

        # Moving the card to top-left updates its zone column to "Rückenwind".
        self.assertIsNone(move_card(board, owner_p, card, 40, 40))
        card.refresh_from_db()
        self.assertEqual((card.pos_x, card.pos_y, card.column.title), (40, 40, "Rückenwind"))

        # Changing sticky note tone works in collect/group, rejected in vote.
        self.assertIsNone(set_card_tone(board, owner_p, card, "blue"))
        card.refresh_from_db()
        self.assertEqual(card.tone, "blue")
        set_phase(board, RetroBoard.PHASE_VOTE)
        self.assertIsNotNone(move_card(board, owner_p, card, 100, 100))
        self.assertIsNotNone(set_card_tone(board, owner_p, card, "green"))

        # Follow-up retro preserves mode, canvas_template and zones.
        follow_up = duplicate_retro(board, "Sprint 13 Segelboot")
        self.assertEqual(follow_up.mode, RetroBoard.MODE_CANVAS)
        self.assertEqual(follow_up.canvas_template, RetroBoard.CANVAS_SAILBOAT)
        self.assertEqual(
            list(follow_up.columns.values_list("title", flat=True)),
            ["Rückenwind", "Insel / Ziel", "Anker", "Riffe / Risiken"],
        )

        # Data export includes mode, canvas_template and card coordinates/tone.
        buffer = BytesIO()
        write_user_export(self.owner, buffer)
        exported = json.loads(zipfile.ZipFile(buffer).read("retros.json").decode())
        first = next(row for row in exported if row["title"] == "Sprint 12 Segelboot")
        self.assertEqual(first["mode"], "canvas")
        self.assertEqual(first["canvas_template"], "sailboat")
        self.assertEqual(first["topics"][0]["pos_x"], 40)
        self.assertEqual(first["topics"][0]["pos_y"], 40)
        self.assertEqual(first["topics"][0]["tone"], "blue")

    def test_create_dialog_supports_mode_and_canvas_template_validation(self):
        self.client.login(username="lea", password="secret-12345")
        page = self.client.get("/tools/retro/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="mode"')
        self.assertContains(page, 'value="canvas"')
        self.assertContains(page, "Segelboot")
        self.assertContains(page, "Heißluftballon")
        self.assertContains(page, "Seestern")

        # Invalid mode is rejected.
        bad_mode = self.client.post(
            "/tools/retro/",
            {"form_name": "retro_create", "title": "Ungültig", "mode": "bogus"},
        )
        self.assertEqual(bad_mode.status_code, 302)
        self.assertFalse(RetroBoard.objects.filter(title="Ungültig").exists())

        # Invalid canvas template is rejected.
        bad_tpl = self.client.post(
            "/tools/retro/",
            {
                "form_name": "retro_create",
                "title": "Fehlende Vorlage",
                "mode": "canvas",
                "canvas_template": "unknown",
            },
        )
        self.assertEqual(bad_tpl.status_code, 302)
        self.assertFalse(RetroBoard.objects.filter(title="Fehlende Vorlage").exists())

        # Valid canvas creation redirects to the new board and shows badge on list.
        resp = self.client.post(
            "/tools/retro/",
            {
                "form_name": "retro_create",
                "title": "Ballon-Retro",
                "mode": "canvas",
                "canvas_template": "balloon",
            },
        )
        board = RetroBoard.objects.get(title="Ballon-Retro")
        self.assertRedirects(resp, f"/tools/retro/{board.pk}/", fetch_redirect_response=False)
        self.assertEqual((board.mode, board.canvas_template), ("canvas", "balloon"))
        list_page = self.client.get("/tools/retro/")
        self.assertContains(list_page, "Heißluftballon")

    def test_canvas_view_renders_svg_stickies_and_handles_move_and_tone_posts(self):
        self.client.login(username="lea", password="secret-12345")
        board = create_retro(
            self.owner,
            "Segelboot-Test",
            "",
            mode=RetroBoard.MODE_CANVAS,
            canvas_template=RetroBoard.CANVAS_SAILBOAT,
        )
        url = f"/tools/retro/{board.pk}/"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "data-retro-canvas-stage")
        self.assertContains(page, "Rückenwind")
        self.assertContains(page, "retro-canvas-add-dialog")

        # Add a sticky note at coordinates via POST.
        self.client.post(
            url,
            {
                "form_name": "retro_card_add",
                "text": "Gute Doku",
                "pos_x": "120",
                "pos_y": "140",
                "tone": "green",
            },
        )
        card = board.cards.get()
        self.assertEqual(
            (card.pos_x, card.pos_y, card.tone, card.column.title), (120, 140, "green", "Rückenwind")
        )

        # Move via JSON POST (pointer drag).
        move_resp = self.client.post(
            url,
            {
                "form_name": "retro_card_move",
                "card_id": card.pk,
                "pos_x": "1100",
                "pos_y": "700",
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(move_resp.status_code, 200)
        payload = move_resp.json()
        self.assertTrue(payload["ok"])
        self.assertEqual((payload["pos_x"], payload["pos_y"]), (1100, 700))
        card.refresh_from_db()
        self.assertEqual(card.column.title, "Riffe / Risiken")

        # Change sticky note color via JSON POST (optimistic canvas path).
        tone_resp = self.client.post(
            url,
            {"form_name": "retro_card_tone", "card_id": card.pk, "tone": "violet"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(tone_resp.status_code, 200)
        self.assertEqual(tone_resp.json()["tone"], "violet")
        card.refresh_from_db()
        self.assertEqual(card.tone, "violet")

    def test_canvas_live_state_and_participant_cursors(self):
        self.client.login(username="lea", password="secret-12345")
        board = create_retro(
            self.owner,
            "Live-Fläche",
            "",
            mode=RetroBoard.MODE_CANVAS,
            canvas_template=RetroBoard.CANVAS_BALLOON,
        )
        guest = Client()
        guest.post(f"/retro/join/{board.join_token}/", {"name": "Kim"})
        url = f"/tools/retro/{board.pk}/"

        self.client.post(
            url, {"form_name": "retro_card_add", "text": "Schneller Build", "pos_x": "200", "pos_y": "180"}
        )
        card = board.cards.get()

        # Guest sends a cursor position; owner sees Kim's cursor, guest does not see their own.
        cursor_resp = guest.post(
            url,
            {"form_name": "retro_cursor", "pos_x": "640", "pos_y": "320"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(cursor_resp.status_code, 200)

        owner_state = self.client.get(f"{url}?canvas_state=1").json()
        self.assertEqual(owner_state["phase"], "collect")
        self.assertEqual(owner_state["positions"][0]["id"], card.pk)
        self.assertEqual((owner_state["positions"][0]["x"], owner_state["positions"][0]["y"]), (200, 180))
        self.assertEqual(len(owner_state["cursors"]), 1)
        self.assertEqual(owner_state["cursors"][0]["name"], "Kim")
        self.assertEqual((owner_state["cursors"][0]["x"], owner_state["cursors"][0]["y"]), (640, 320))

        guest_state = guest.get(f"{url}?canvas_state=1").json()
        self.assertEqual(guest_state["cursors"], [])

        # Second guest updates cursor independently: per-participant cache keys must never overwrite each other.
        guest2 = Client()
        guest2.post(f"/retro/join/{board.join_token}/", {"name": "Sam"})
        guest2.post(
            url,
            {"form_name": "retro_cursor", "pos_x": "120", "pos_y": "450"},
            HTTP_ACCEPT="application/json",
        )
        owner_state_both = self.client.get(f"{url}?canvas_state=1").json()
        by_name = {c["name"]: (c["x"], c["y"]) for c in owner_state_both["cursors"]}
        self.assertEqual(by_name, {"Kim": (640, 320), "Sam": (120, 450)})

    def test_canvas_phases_hidden_cards_grouping_voting_presenting_and_guards(self):
        self.client.login(username="lea", password="secret-12345")
        board = create_retro(
            self.owner,
            "Phasen-Fläche",
            "",
            mode=RetroBoard.MODE_CANVAS,
            canvas_template=RetroBoard.CANVAS_SAILBOAT,
            hide_cards=True,
            hide_votes=True,
        )
        guest = Client()
        guest.post(f"/retro/join/{board.join_token}/", {"name": "Kim"})
        url = f"/tools/retro/{board.pk}/"

        # Collect: guest adds a card; owner does NOT receive guest's text while hide_cards is on.
        guest.post(
            url, {"form_name": "retro_card_add", "text": "Geheimer Gasttext", "pos_x": "100", "pos_y": "120"}
        )
        self.client.post(
            url, {"form_name": "retro_card_add", "text": "Eigener Text", "pos_x": "900", "pos_y": "120"}
        )
        guest_card = board.cards.get(text="Geheimer Gasttext")
        owner_card = board.cards.get(text="Eigener Text")

        owner_collect = self.client.get(url)
        self.assertNotContains(owner_collect, "Geheimer Gasttext")
        self.assertContains(owner_collect, "verdeckt")
        self.assertContains(owner_collect, "Eigener Text")

        # Grouping rejected during collect.
        self.client.post(
            url, {"form_name": "retro_group", "card_id": guest_card.pk, "target_id": owner_card.pk}
        )
        guest_card.refresh_from_db()
        self.assertIsNone(guest_card.group_id)

        # Group phase: cards revealed, grouping & ungrouping work.
        self.client.post(url, {"form_name": "retro_phase", "phase": "group"})
        owner_group = self.client.get(url)
        self.assertContains(owner_group, "Geheimer Gasttext")
        self.client.post(
            url, {"form_name": "retro_group", "card_id": guest_card.pk, "target_id": owner_card.pk}
        )
        guest_card.refresh_from_db()
        self.assertEqual(guest_card.group_id, owner_card.pk)

        # Vote phase: voting works, hide_votes hides guest's votes from owner, move/tone rejected.
        self.client.post(url, {"form_name": "retro_phase", "phase": "vote"})
        guest.post(url, {"form_name": "retro_vote", "card_id": owner_card.pk})
        move_blocked = self.client.post(
            url,
            {"form_name": "retro_card_move", "card_id": owner_card.pk, "pos_x": "300", "pos_y": "300"},
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(move_blocked.status_code, 400)
        owner_vote_ctx = self.client.get(url).context["canvas_cards"][0]
        self.assertIsNone(owner_vote_ctx["votes"])

        # Discuss phase: votes shown, presenting and discussed work.
        self.client.post(url, {"form_name": "retro_phase", "phase": "discuss"})
        self.client.post(url, {"form_name": "retro_present", "card_id": owner_card.pk})
        discuss_page = self.client.get(url)
        self.assertIsNotNone(discuss_page.context["presented"])
        self.assertEqual(discuss_page.context["presented"]["votes"], 1)
        self.client.post(url, {"form_name": "retro_discussed", "card_id": owner_card.pk, "discussed": "1"})
        owner_card.refresh_from_db()
        self.assertTrue(owner_card.discussed)

    def test_canvas_actions_previous_actions_rating_summary_note_and_guest_access(self):
        self.client.login(username="lea", password="secret-12345")
        board = create_retro(
            self.owner,
            "Sprint 14 Segelboot",
            "",
            mode=RetroBoard.MODE_CANVAS,
            canvas_template=RetroBoard.CANVAS_SAILBOAT,
        )
        url = f"/tools/retro/{board.pk}/"

        # Non-participant gets 404.
        stranger = Client()
        stranger.login(username="ben", password="secret-12345")
        self.assertEqual(stranger.get(url).status_code, 404)

        # Guest joins via invite link, adds a card in "Riffe / Risiken", owner adds one in "Rückenwind".
        guest = Client()
        guest.post(f"/retro/join/{board.join_token}/", {"name": "Kim"})
        self.client.post(
            url, {"form_name": "retro_card_add", "text": "Gutes Pairing", "pos_x": "100", "pos_y": "100"}
        )
        guest.post(
            url, {"form_name": "retro_card_add", "text": "Flaky Tests", "pos_x": "1100", "pos_y": "700"}
        )

        # Discuss phase shows Actions sidebar; guest adds an action.
        self.client.post(url, {"form_name": "retro_phase", "phase": "discuss"})
        discuss = guest.get(url)
        self.assertContains(discuss, "Actions")
        guest.post(url, {"form_name": "retro_action_add", "title": "CI stabilisieren"})

        # Done phase: rating, summary, and save_as_note groups cards by template zones.
        self.client.post(url, {"form_name": "retro_phase", "phase": "done"})
        self.client.post(url, {"form_name": "retro_rate", "score": "5"})
        guest.post(url, {"form_name": "retro_rate", "score": "4"})
        done_page = self.client.get(url)
        self.assertContains(done_page, "Zusammenfassung")
        self.assertContains(done_page, "CI stabilisieren")

        self.client.post(url, {"form_name": "retro_note"})
        note = Note.objects.get()
        self.assertIn("Rückenwind", note.plain_text)
        self.assertIn("Gutes Pairing", note.plain_text)
        self.assertIn("Riffe / Risiken", note.plain_text)
        self.assertIn("Flaky Tests", note.plain_text)
        self.assertIn("CI stabilisieren", note.plain_text)

        # Follow-up canvas retro preserves mode/template and shows previous actions during collect.
        self.client.post(url, {"form_name": "retro_duplicate", "title": "Sprint 15 Segelboot"})
        follow_up = RetroBoard.objects.get(title="Sprint 15 Segelboot")
        self.assertEqual((follow_up.mode, follow_up.canvas_template), ("canvas", "sailboat"))
        follow_page = self.client.get(f"/tools/retro/{follow_up.pk}/")
        self.assertContains(follow_page, "CI stabilisieren")

        # Owner can switch canvas preset live while keeping existing cards, and customize zone names.
        self.client.post(
            url, {"form_name": "retro_canvas_template", "canvas_template": RetroBoard.CANVAS_STARFISH}
        )
        board.refresh_from_db()
        self.assertEqual(board.canvas_template, RetroBoard.CANVAS_STARFISH)
        self.assertEqual(board.columns.count(), 5)
        self.assertEqual(board.cards.count(), 2)

        first_zone = board.columns.first()
        self.client.post(
            url,
            {
                "form_name": "retro_column_edit",
                "column_id": first_zone.pk,
                "title": "Mehr Automatisierung",
                "tone": "violet",
            },
        )
        first_zone.refresh_from_db()
        self.assertEqual((first_zone.title, first_zone.tone), ("Mehr Automatisierung", "violet"))

    def test_icebreaker_works_in_column_and_canvas_modes(self):
        self.client.login(username="lea", password="secret-12345")

        # Create column retro with an icebreaker.
        self.client.post(
            "/tools/retro/",
            {
                "form_name": "retro_create",
                "title": "Spalten-Icebreaker",
                "mode": "columns",
                "template": "start_stop",
                "icebreaker": "Welches Wetter war der Sprint?",
            },
        )
        col_board = RetroBoard.objects.get(title="Spalten-Icebreaker")
        self.assertEqual(col_board.icebreaker, "Welches Wetter war der Sprint?")
        col_url = f"/tools/retro/{col_board.pk}/"
        self.assertContains(self.client.get(col_url), "Welches Wetter war der Sprint?")

        # Owner and guest answer the icebreaker.
        guest = Client()
        guest.post(f"/retro/join/{col_board.join_token}/", {"name": "Kim"})
        self.client.post(col_url, {"form_name": "retro_icebreaker_answer", "answer": "Sonnig mit Böen"})
        guest.post(col_url, {"form_name": "retro_icebreaker_answer", "answer": "Heiter"})
        page = self.client.get(col_url)
        self.assertContains(page, "Sonnig mit Böen")
        self.assertContains(page, "Heiter")

        # Note export includes icebreaker and answers.
        self.client.post(col_url, {"form_name": "retro_phase", "phase": "done"})
        self.client.post(col_url, {"form_name": "retro_note"})
        note = Note.objects.get()
        self.assertIn("Welches Wetter war der Sprint?", note.plain_text)
        self.assertIn("Sonnig mit Böen", note.plain_text)

        # Canvas retro with icebreaker set via settings dialog.
        canvas_board = create_retro(
            self.owner,
            "Canvas-Icebreaker",
            "",
            mode=RetroBoard.MODE_CANVAS,
            canvas_template=RetroBoard.CANVAS_SAILBOAT,
        )
        canvas_url = f"/tools/retro/{canvas_board.pk}/"
        self.client.post(
            canvas_url,
            {
                "form_name": "retro_settings",
                "title": canvas_board.title,
                "icebreaker": "Ein Wort für heute?",
                "max_cards": 5,
                "votes_per_person": 5,
                "votes_per_card": 3,
                "timer_minutes": 5,
                "anonymous": "on",
                "hide_cards": "on",
                "hide_votes": "on",
                "join_enabled": "on",
            },
        )
        canvas_board.refresh_from_db()
        self.assertEqual(canvas_board.icebreaker, "Ein Wort für heute?")
        self.assertContains(self.client.get(canvas_url), "Ein Wort für heute?")

    def test_card_reactions_and_svg_export(self):
        from app.models import RetroCard, RetroCardReaction

        board = create_retro(
            self.owner,
            "Export-Retro",
            "",
            mode=RetroBoard.MODE_CANVAS,
            canvas_template=RetroBoard.CANVAS_SAILBOAT,
            hide_cards=True,
        )
        url = f"/tools/retro/{board.pk}/"
        col = board.columns.first()
        self.client.force_login(self.owner)
        self.client.post(
            url,
            {
                "form_name": "retro_card_add",
                "column_id": col.pk,
                "text": "Schneller Build",
                "pos_x": 120,
                "pos_y": 140,
            },
        )
        card = RetroCard.objects.get(board=board)

        # Guest joins; cannot react to hidden card in collect phase.
        guest_client = self.client.__class__()
        guest_client.post(f"/retro/join/{board.join_token}/", {"name": "Gast"})
        guest_client.post(url, {"form_name": "retro_card_react", "card_id": card.pk, "emoji": "🔥"})
        self.assertEqual(RetroCardReaction.objects.filter(card=card).count(), 0)

        # Move to discuss phase -> guest and owner can toggle reactions.
        self.client.post(url, {"form_name": "retro_phase", "phase": "discuss"})
        guest_client.post(url, {"form_name": "retro_card_react", "card_id": card.pk, "emoji": "🔥"})
        self.client.post(url, {"form_name": "retro_card_react", "card_id": card.pk, "emoji": "🔥"})
        self.assertEqual(RetroCardReaction.objects.filter(card=card, emoji="🔥").count(), 2)
        self.assertContains(self.client.get(url), "🔥")

        # Toggle off removes owner's reaction.
        self.client.post(url, {"form_name": "retro_card_react", "card_id": card.pk, "emoji": "🔥"})
        self.assertEqual(RetroCardReaction.objects.filter(card=card, emoji="🔥").count(), 1)

        # SVG export works for canvas board and includes title, card text and reaction.
        svg_res = self.client.get(f"{url}?export=svg")
        self.assertEqual(svg_res.status_code, 200)
        self.assertIn("image/svg+xml", svg_res["Content-Type"])
        svg_body = svg_res.content.decode("utf-8")
        self.assertIn("<svg ", svg_body)
        self.assertIn("Export-Retro", svg_body)
        self.assertIn("Schneller Build", svg_body)
        self.assertIn("🔥 1", svg_body)

        # Done phase blocks new reactions.
        self.client.post(url, {"form_name": "retro_phase", "phase": "done"})
        self.client.post(url, {"form_name": "retro_card_react", "card_id": card.pk, "emoji": "👍"})
        self.assertEqual(RetroCardReaction.objects.filter(card=card, emoji="👍").count(), 0)
