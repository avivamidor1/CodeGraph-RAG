"""12.13: the nightly update with no services: GitHub and Railway are played by httpx
transports, and the build by a function (``test_nightly_repo``'s rehearsal runs the real one)."""

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from codegraph.config import Settings
from codegraph.serving import nightly as job
from codegraph.serving.nightly import NightlyError, Pin

REPO = "me/demo"
ASSETS = f"https://api.github.com/repos/{REPO}/releases/assets"
OLD = Pin(f"{ASSETS}/1", "a" * 64)
NEW = Pin(f"{ASSETS}/2", "b" * 64)
SECRET = "sealed-value-nobody-may-see"


class FakeGitHub:
    def __init__(self, newest: str = "0.168.4") -> None:
        self.newest, self.releases, self.calls = newest, {}, []
        self.assets = {OLD.url: "codegraph-index-fastapi-0.165.2.tar.gz"}
        self.client = job.GitHub("gh-token", REPO, transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append((request.method, url))
        if url.endswith("/repos/fastapi/fastapi/releases/latest"):
            return httpx.Response(200, json={"tag_name": self.newest})
        if request.method == "GET" and url in self.assets:
            return httpx.Response(200, json={"name": self.assets[url]})
        if "/releases/tags/" in url:
            found = self.releases.get(url.rsplit("/", 1)[1])
            return httpx.Response(200, json=found) if found else httpx.Response(404)
        if request.method == "POST" and url.endswith(f"/repos/{REPO}/releases"):
            self.draft = json.loads(request.content)
            return httpx.Response(
                201,
                json={
                    "url": f"https://api.github.com/repos/{REPO}/releases/9",
                    "upload_url": "https://uploads.github.com/r/9/assets{?name,label}",
                },
            )
        if request.url.host == "uploads.github.com":
            self.uploaded = (request.url.params["name"], request.read())
            return httpx.Response(201, json={"url": NEW.url, "digest": f"sha256:{NEW.sha256}"})
        if request.method == "PATCH":
            self.published = json.loads(request.content)
            return httpx.Response(200, json={})
        return httpx.Response(500)


class FakeRailway:
    """Railway and the site behind it: a pin starts a deployment, which may end badly."""

    def __init__(self, bad: tuple[str, ...] = (), dead: tuple[str, ...] = ()) -> None:
        self.held = False  # Railway waits for GitHub's runs: no deployment starts
        self.bad, self.dead = bad, dead  # archives that fail to deploy, or deploy and do not serve
        self.pin, self.pins, self.deployments = OLD, [], [("d0", "SUCCESS")]
        self.refuse_changes = False
        self.client = job.Railway("token", "svc", transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["project-access-token"] == "token"
        body = json.loads(request.content)
        query, given = body["query"], body["variables"]
        if "projectToken" in query:
            return self.data(projectToken={"projectId": "p", "environmentId": "e"})
        if "variableCollectionUpsert" in query:
            if self.refuse_changes:
                return httpx.Response(200, json={"errors": [{"message": SECRET}], "data": None})
            change = given["input"]
            assert change["replace"] is False and change["serviceId"] == "svc"
            assert set(change["variables"]) == {"SERVE_BUNDLE_URL", "SERVE_BUNDLE_SHA256"}
            self.pin = Pin(*change["variables"].values())
            self.pins.append(self.pin)
            state = "FAILED" if self.pin.url in self.bad else "SUCCESS"
            state = "WAITING" if self.held else state
            self.deployments.append((f"d{len(self.deployments)}", state))
            return self.data(variableCollectionUpsert=True)
        if "deployments" in query:
            node = dict(zip(("id", "status"), self.deployments[-1], strict=True))
            return self.data(deployments={"edges": [{"node": node}]})
        return self.data(
            variables={
                "SERVE_BUNDLE_URL": self.pin.url,
                "SERVE_BUNDLE_SHA256": self.pin.sha256.upper(),
                "OTHER": SECRET,
            }
        )

    def data(self, **data) -> httpx.Response:
        return httpx.Response(200, json={"data": data})

    def status(self) -> str | None:
        if self.held:
            return "0.165.2"
        if self.deployments[-1][1] != "SUCCESS" or self.pin.url in self.dead:
            return None
        return {OLD.url: "0.165.2", NEW.url: "0.168.4"}[self.pin.url]


class Clock:
    now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def settings(**changes) -> Settings:
    values = {"app_admin_email": "boss@example.com", "app_public_url": "https://demo.example"}
    return Settings(_env_file=None, github_token="gh-token", **{**values, **changes})


def switch(railway: FakeRailway) -> None:
    clock = Clock()
    releases = ("0.165.2", "0.168.4")
    job.switch(railway.client, NEW, OLD, releases, railway.status, sleep=clock.sleep, clock=clock)


class Night:
    def __init__(self, tmp_path: Path, github: FakeGitHub, railway: FakeRailway) -> None:
        self.github, self.railway, self.emails, self.said = github, railway, [], []
        self.built = 0
        self.folder = tmp_path
        self.on = job.Services(github.client, railway.client, railway.status, self.emails.append)

    def build(self, settings, decision, *, token, folder, dry_run, say):
        self.built += 1
        result = job.Result(decision.live, decision.newest, "c" * 40, 0.06, (10160, 10278), 227)
        if dry_run:
            return result, None, ""
        archive = folder / "new.tar.gz"
        archive.write_bytes(b"archive")
        return result, archive, NEW.sha256

    def run(self, **how) -> int:
        clock = Clock()

        def switcher(*args) -> None:
            job.switch(*args, sleep=clock.sleep, clock=clock)

        how = {"builder": self.build, "switcher": switcher, **how}
        code, self.decision = job.nightly(
            settings(), folder=self.folder, on=self.on, say=self.said.append, **how
        )
        return code


@pytest.fixture
def night(tmp_path: Path) -> Night:
    return Night(tmp_path, FakeGitHub(), FakeRailway())


def test_a_quiet_night_changes_and_sends_nothing(tmp_path) -> None:
    for newest in ("0.165.2", "0.165.1", "0.99.9"):  # the same, or a fix of an older line
        night = Night(tmp_path, FakeGitHub(newest), FakeRailway())
        assert night.run() == 0
        assert night.decision.action == "none"
        assert (night.built, night.emails, night.railway.pins) == (0, [], [])


def test_a_new_release_is_built_published_switched_and_reported(night) -> None:
    assert night.run(run_url="https://github.com/run/1") == 0
    assert night.github.draft["draft"] is True and night.github.published == {"draft": False}
    assert night.github.draft["tag_name"] == "index-fastapi-0.168.4"
    assert night.github.uploaded == ("codegraph-index-fastapi-0.168.4.tar.gz", b"archive")
    assert night.railway.pins == [NEW]
    (email,) = night.emails
    assert email.to == "boss@example.com" and "0.168.4 (it was 0.165.2)" in email.text
    assert "227 files" in email.text and "$0.06" in email.text


def test_a_check_and_a_dry_run_change_and_send_nothing(night) -> None:
    assert night.run(check_only=True) == 0 and night.decision.action == "update"
    assert night.built == 0
    assert night.run(dry_run=True) == 0 and night.built == 1
    assert any("$0.0600" in line for line in night.said)
    assert (night.railway.pins, night.emails) == ([], [])
    assert not any(method != "GET" for method, _ in night.github.calls)


def test_an_archive_that_failed_to_go_live_waits_for_a_person(night) -> None:
    asset = {
        "name": "codegraph-index-fastapi-0.168.4.tar.gz",
        "url": NEW.url,
        "digest": f"sha256:{NEW.sha256}",
    }
    night.github.releases["index-fastapi-0.168.4"] = {"assets": [asset]}
    assert night.run() == 0 and night.decision.action == "held"
    assert (night.railway.pins, night.emails) == ([], [])
    assert night.run(retry=True) == 0  # and it is not built, or paid for, again
    assert night.built == 0 and night.railway.pins == [NEW] and len(night.emails) == 1


@pytest.mark.parametrize("how", [{"bad": (NEW.url,)}, {"dead": (NEW.url,)}])
def test_a_release_that_does_not_serve_is_taken_back(tmp_path, how) -> None:
    night = Night(tmp_path, FakeGitHub(), FakeRailway(**how))
    assert night.run() == 1
    assert night.railway.pins == [NEW, OLD] and night.railway.status() == "0.165.2"
    (email,) = night.emails
    assert "failed" in email.subject and "The site is back on 0.165.2" in email.text


def test_when_going_back_fails_too_the_message_says_so() -> None:
    with pytest.raises(NightlyError, match="THE SITE MAY BE DOWN"):
        switch(FakeRailway(bad=(NEW.url, OLD.url)))


def test_a_held_deployment_is_named_without_a_false_alarm() -> None:
    railway = FakeRailway()
    railway.held = True
    with pytest.raises(NightlyError, match="Wait for CI") as caught:
        switch(railway)
    assert "is up and says it serves 0.165.2" in str(caught.value)
    assert "MAY BE DOWN" not in str(caught.value)
    assert railway.pin == OLD


def test_a_refused_change_is_not_undone_and_its_answer_is_not_quoted() -> None:
    railway = FakeRailway()
    railway.refuse_changes = True
    with pytest.raises(NightlyError, match="Nothing was switched") as caught:
        switch(railway)
    assert SECRET not in str(caught.value) and railway.pins == []


def test_nothing_is_switched_when_the_live_index_moved_meanwhile() -> None:
    railway = FakeRailway()
    railway.pin = Pin(OLD.url, "c" * 64)
    with pytest.raises(NightlyError, match="changed while"):
        switch(railway)
    assert railway.pins == []


def test_a_silent_site_stops_the_job_before_it_costs_anything(tmp_path) -> None:
    night = Night(tmp_path, FakeGitHub(), FakeRailway(dead=(OLD.url,)))
    assert night.run() == 1 and night.built == 0 and len(night.emails) == 1


def test_a_failed_build_leaves_the_site_and_hides_foreign_errors(night) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError(f"key {SECRET}")

    assert night.run(builder=broken) == 1
    assert night.railway.pins == [] and night.built == 0
    assert "an unexpected RuntimeError" in night.emails[0].text
    assert SECRET not in night.emails[0].text


def test_an_email_that_cannot_be_sent_does_not_undo_the_update(night) -> None:
    from codegraph.api.mail import MailError

    def refuse(email) -> None:
        raise MailError("quota")

    night.on.send = refuse
    assert night.run() == 0 and night.railway.pins == [NEW]
    assert any("not sent" in line for line in night.said)


def test_releases_and_sizes_and_searches_are_judged() -> None:
    assert job.version("0.100.0") > job.version("0.99.9")
    with pytest.raises(NightlyError):
        job.version("0.169.0rc1")
    job.check_size(10_000, 10_300)
    for new in (0, 6_000, 16_000):
        with pytest.raises(NightlyError, match="too different"):
            job.check_size(10_000, new)
    answers = {q: [path + "x"] for q, path in job.PROBES}
    job.check_answers(answers.get)
    answers[job.PROBES[0][0]] = ["tests/a.py"]
    job.check_answers(answers.get)  # one may move
    answers[job.PROBES[1][0]] = []
    with pytest.raises(NightlyError, match="test searches"):
        job.check_answers(answers.get)


def test_an_address_outside_this_repository_is_refused() -> None:
    with pytest.raises(NightlyError, match="not an asset"):
        FakeGitHub().client.asset_name("https://evil.example/x")


def test_what_is_not_set_is_named() -> None:
    with pytest.raises(NightlyError, match="RAILWAY_TOKEN, RAILWAY_SERVICE_ID"):
        job.services(settings(github_repository=REPO, railway_token=" "))


def test_the_site_is_believed_only_when_ready() -> None:
    def site(payload):
        transport = httpx.MockTransport(lambda r: httpx.Response(200, json=payload))
        return job.served_now("https://demo.example/", transport=transport)

    assert site({"state": "ready", "release": "0.168.4"}) == "0.168.4"
    assert site({"state": "updating", "release": "0.168.4"}) is None
    assert site([]) is None


def test_the_command_tells_the_next_steps(tmp_path, monkeypatch) -> None:
    from codegraph.cli import build_parser

    monkeypatch.setattr(
        job, "nightly", lambda *a, **k: (0, SimpleNamespace(action="update", kept=k))
    )
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    args = build_parser().parse_args(["serve", "nightly", "--check"])
    assert args.handler(args) == 0
    assert (tmp_path / "out").read_text() == "action=update\n"
