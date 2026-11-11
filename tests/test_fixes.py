"""Cases found by running FRIDAY against realistic emails and a large tracker."""
import csv
import os
import tempfile
import unittest

from tracker.job_emails import ASSESSMENT, CONFIRMATION, INTERVIEW, OTHER, REJECTED, classify, extract
from tracker.models import Email
from tracker.open_jobs import Job, select
from tracker.storage import CsvTable, SheetTable
from tracker.tracker import UNCLEAR, apply_email


def mail(sender, subject, text, day="2026-11-05"):
    return Email(id=subject, thread_id=subject, sender=sender, subject=subject, date=day, text=text)


class UnfortunatelyTest(unittest.TestCase):
    def test_confirmation_that_says_unfortunately_is_not_a_rejection(self):
        e = mail("Stripe <no-reply@stripe.com>", "Thanks for applying to Stripe",
                 "We received your application for Software Engineer, New Grad. Unfortunately we can't respond "
                 "to every applicant individually, but we will reach out if there is a match.")
        self.assertEqual(classify(e), CONFIRMATION)

    def test_recruiter_who_is_unfortunately_busy_is_an_interview(self):
        e = mail("Sarah Kim <sarah@ramp.com>", "Ramp - next steps",
                 "I'd love to set up a 30 minute intro chat about the Software Engineer role. Unfortunately I'm "
                 "out Thursday, but here's my Calendly: https://calendly.com/sarah-ramp/30min")
        self.assertEqual(classify(e), INTERVIEW)
        self.assertEqual(extract(e).company, "Ramp")

    def test_unfortunately_about_the_application_is_still_a_rejection(self):
        for text in ("Unfortunately, we will not be moving forward with your candidacy.",
                     "Unfortunately we have decided to proceed with other applicants.",
                     "Unfortunately, the position has been filled."):
            self.assertEqual(classify(mail("Acme <no-reply@ashbyhq.com>", "Acme application update", text)), REJECTED)


class SoftRejectionTest(unittest.TestCase):
    def test_polite_wordings(self):
        for text in ("We appreciate you taking the time to apply. We won't be progressing your application.",
                     "We have chosen to move ahead with candidates whose experience more closely matches our needs.",
                     "We are moving forward with other candidates for this role.",
                     "After reviewing your background, we have decided not to proceed at this time.",
                     "You were not selected for this position."):
            e = mail("Acme <no-reply@greenhouse-mail.io>", "Thank you from Acme", text)
            self.assertEqual(classify(e), REJECTED, text)


class RecruiterEmailTest(unittest.TestCase):
    def test_a_call_about_a_role(self):
        e = mail("Priya from Atlassian <priya@atlassian.com>", "Re: Software Engineer application",
                 "Thanks Naman. Are you free for a quick call Thursday or Friday to talk through the role?")
        self.assertEqual(classify(e), INTERVIEW)

    def test_a_call_that_has_nothing_to_do_with_a_job(self):
        e = mail("Dan <dan@acme-saas.com>", "Following up on our demo",
                 "Do you have time for a quick call this week to go over pricing?")
        self.assertEqual(classify(e), OTHER)

    def test_a_friend_asking_about_the_job_search(self):
        e = mail("Mom <mom@gmail.com>", "call me", "Are you free for a quick call tonight? How is the job application going")
        self.assertEqual(classify(e), OTHER)

    def test_team_names_are_not_the_company(self):
        e = mail("Amazon Student Programs <noreply@mail.amazon.jobs>", "Amazon SDE Online Assessment",
                 "You are invited to complete the Amazon online assessment.")
        self.assertEqual(classify(e), ASSESSMENT)
        self.assertEqual(extract(e).company, "Amazon")

    def test_company_named_like_a_person_keeps_its_name(self):
        e = mail("Morgan Stanley <morgan.stanley@morganstanley.com>", "Thank you for applying", "Thanks for applying.")
        self.assertEqual(extract(e).company, "Morgan Stanley")


class RolelessRejectionTest(unittest.TestCase):
    def rows(self):
        rows = []
        for role in ("Software Engineer, New Grad", "Software Engineer, Early Career (AI)"):
            apply_email(rows, mail("x", role, ""), {"kind": CONFIRMATION, "company": "Notion", "role": role})
        return rows

    def test_two_open_roles_are_left_alone_and_marked_to_check(self):
        rows = self.rows()
        change = apply_email(rows, mail("x", "r", ""), {"kind": REJECTED, "company": "Notion", "role": ""})
        self.assertTrue(change.startswith("? Notion"))
        self.assertEqual([r["Status"] for r in rows], [CONFIRMATION, CONFIRMATION])
        self.assertEqual([r["Next action"] for r in rows], [UNCLEAR, UNCLEAR])

    def test_one_open_role_is_rejected(self):
        rows = self.rows()
        apply_email(rows, mail("x", "r1", ""), {"kind": REJECTED, "company": "Notion", "role": "Software Engineer, New Grad"})
        apply_email(rows, mail("x", "r2", ""), {"kind": REJECTED, "company": "Notion", "role": ""})
        self.assertEqual([r["Status"] for r in rows], [REJECTED, REJECTED])

    def test_news_without_a_role_goes_to_the_open_application(self):
        rows = self.rows()
        apply_email(rows, mail("x", "r1", ""), {"kind": REJECTED, "company": "Notion", "role": "Software Engineer, Early Career (AI)"})
        apply_email(rows, mail("x", "i", ""), {"kind": INTERVIEW, "company": "Notion", "role": ""})
        self.assertEqual([r["Status"] for r in rows], [INTERVIEW, REJECTED])


class FakeSheets:
    def __init__(self):
        self.calls = []

    def get(self, **kw):
        return self

    def values(self):
        return self

    def update(self, **kw):
        self.calls.append(("update", kw))
        return self

    def clear(self, **kw):
        self.calls.append(("clear", kw))
        return self

    def execute(self):
        return {"sheets": [{"properties": {"title": "Emails"}}]}


class StorageTest(unittest.TestCase):
    def test_sheet_stores_email_text_as_text_and_clears_old_rows(self):
        sheets = FakeSheets()
        SheetTable(sheets, "id", "Emails", ["Subject"]).save([{"Subject": '=IMPORTXML("http://x","//a")'}])
        (_, update), (_, clear) = sheets.calls
        self.assertEqual(update["valueInputOption"], "RAW")
        self.assertEqual(clear["range"], "'Emails'!A3:ZZ")

    def test_csv_save_replaces_the_file_whole(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "t.csv")
            table = CsvTable(path, ["A"])
            table.save([{"A": "1"}])
            table.save([{"A": "2"}, {"A": "3"}])
            self.assertEqual(os.listdir(folder), ["t.csv"])
            with open(path, newline="") as f:
                self.assertEqual([r["A"] for r in csv.DictReader(f)], ["2", "3"])


class JobOpenerTest(unittest.TestCase):
    def test_one_posting_under_two_links_opens_once(self):
        a = Job(company="Shield AI", role="Software Engineer 1", location="United States", age="3d",
                url="https://jobs.ashbyhq.com/shield/955d/application")
        b = Job(company="Shield AI", role="Software Engineer 1", location="United States", age="3d",
                url="https://jobs.ashbyhq.com/f7d8/955d/application")
        c = Job(company="Shield AI", role="Software Engineer 1", location="Dallas, TX", age="3d",
                url="https://jobs.ashbyhq.com/shield/1111/application")
        self.assertEqual(select([a, b, c]), [a, c])


if __name__ == "__main__":
    unittest.main()
