import io
import json
import zipfile

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from app.models import (
    PokerRound,
    PokerSession,
    Sprint,
    SystemSettings,
    Task,
    TaskList,
    TicketEvent,
)
from app.services.data_export import write_user_export
from app.services.poker import add_round, create_session, import_tickets

User = get_user_model()


class PlanningPokerTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="lea", password="secret-12345")
        self.teammate = User.objects.create_user(username="ben", password="secret-12345")
        self.stranger = User.objects.create_user(username="kai", password="secret-12345")
        self.project = TaskList.objects.create(owner=self.owner, name="Lunora", key="LUN")
        self.sprint = Sprint.objects.create(owner=self.owner, name="Sprint 3", state=Sprint.STATE_ACTIVE)
        self.ticket = Task.objects.create(
            user=self.owner,
            task_list=self.project,
            sprint=self.sprint,
            title="Login schneller machen",
            number=1,
        )

    def test_create_session_appears_on_tools_hub_and_list(self):
        self.client.login(username="lea", password="secret-12345")
        hub = self.client.get("/tools/")
        self.assertEqual(hub.status_code, 200)
        self.assertContains(hub, "Planning Poker")

        overview = self.client.get("/tools/poker/")
        self.assertEqual(overview.status_code, 200)
        self.assertContains(overview, "/static/dist/css/poker.min.css")

        res = self.client.post(
            "/tools/poker/",
            {
                "form_name": "poker_create",
                "title": "Sprint 3 Schätzung",
                "deck": PokerSession.DECK_FIBONACCI,
                "project_id": str(self.project.pk),
                "import_open": "1",
            },
            follow=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "/static/dist/css/poker.min.css")
        self.assertContains(res, "/static/dist/js/poker.min.js")
        session = PokerSession.objects.get()
        self.assertEqual(session.title, "Sprint 3 Schätzung")
        self.assertEqual(session.rounds.count(), 1)
        self.assertEqual(session.active_round.task_id, self.ticket.pk)

    def test_guest_join_hidden_votes_reveal_stats_and_apply_story_points(self):
        self.client.login(username="lea", password="secret-12345")
        session = create_session(
            self.owner, "Refinement", deck=PokerSession.DECK_FIBONACCI, project=self.project
        )
        import_tickets(session, self.owner, project_id=self.project.pk, only_unestimated=True)
        url = f"/tools/poker/{session.pk}/"

        # Guest joins without an account via invite link.
        guest = Client()
        join_res = guest.post(f"/poker/join/{session.join_token}/", {"name": "Alex"}, follow=True)
        self.assertEqual(join_res.status_code, 200)
        self.assertContains(join_res, "Refinement")

        # Owner votes 5, guest votes 8. Before reveal, neither sees the other's card value.
        self.client.post(url, {"form_name": "poker_vote", "value": "5"})
        guest.post(url, {"form_name": "poker_vote", "value": "8"})

        owner_hidden = self.client.get(url)
        self.assertContains(owner_hidden, "Abstimmung läuft · 2/2")
        # Owner's seat card is hidden for guest and vice versa (no vote value leaked in seat cards).
        self.assertNotContains(owner_hidden, 'aria-label="Alex: 8"')
        guest_hidden = guest.get(url)
        self.assertNotContains(guest_hidden, 'aria-label="lea: 5"')

        # Guest cannot reveal (owner-only).
        self.assertEqual(guest.post(url, {"form_name": "poker_reveal"}).status_code, 404)

        # Owner reveals: stats (average 6.5, median 6.5) and both cards become visible.
        revealed = self.client.post(url, {"form_name": "poker_reveal"}, follow=True)
        self.assertContains(revealed, "Aufgedeckt")
        self.assertContains(revealed, 'aria-label="Alex: 8"')
        self.assertContains(revealed, "6,5")

        # Owner applies consensus Story Points (8) back to the linked ticket.
        self.client.post(url, {"form_name": "poker_apply_points", "story_points": "8"})
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.story_points, 8)
        self.assertTrue(
            TicketEvent.objects.filter(task=self.ticket, field="story_points", new_value="8").exists()
        )

        # CSV export works.
        csv_res = self.client.get(f"{url}?export=csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("LUN-1", csv_res.content.decode("utf-8"))

    def test_spectator_mode_and_permissions_and_data_export(self):
        session = create_session(self.owner, "Team Poker", deck=PokerSession.DECK_TSHIRT)
        add_round(session, "Neues Feature")
        url = f"/tools/poker/{session.pk}/"

        # Stranger cannot view session without joining.
        self.client.login(username="kai", password="secret-12345")
        self.assertEqual(self.client.get(url).status_code, 404)

        # Teammate joins via link, switches to spectator, and cannot vote while spectating.
        team = Client()
        team.login(username="ben", password="secret-12345")
        team.get(f"/poker/join/{session.join_token}/")
        team.post(url, {"form_name": "poker_toggle_spectator"})
        team.post(url, {"form_name": "poker_vote", "value": "M"})
        self.assertEqual(session.active_round.votes.count(), 0)

        # Reset round clears votes and returns to voting state.
        self.client.login(username="lea", password="secret-12345")
        self.client.post(url, {"form_name": "poker_vote", "value": "L"})
        self.client.post(url, {"form_name": "poker_reveal"})
        self.assertEqual(PokerRound.objects.get(pk=session.active_round_id).state, PokerRound.STATE_REVEALED)
        self.client.post(url, {"form_name": "poker_reset"})
        self.assertEqual(PokerRound.objects.get(pk=session.active_round_id).state, PokerRound.STATE_VOTING)
        self.assertEqual(session.active_round.votes.count(), 0)

        # Data export includes planning_poker.json without join_token.
        buf = io.BytesIO()
        write_user_export(self.owner, buf)
        archive = zipfile.ZipFile(buf)
        exported = json.loads(archive.read("planning_poker.json"))
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["title"], "Team Poker")
        self.assertNotIn("join_token", exported[0])

        # Feature flag disables /tools/poker/ and /poker/join/.
        SystemSettings.objects.update_or_create(pk=1, defaults={"disabled_tools": ["poker"]})
        self.assertEqual(self.client.get("/tools/poker/").status_code, 503)
        self.assertEqual(Client().get(f"/poker/join/{session.join_token}/").status_code, 503)
