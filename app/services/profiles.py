"""What triage means for a given inbox: its categories, priorities and instructions."""

from dataclasses import dataclass

from app.models import Category, Priority


@dataclass(frozen=True)
class MockRule:
    keywords: tuple[str, ...]
    category: Category
    priority: Priority


@dataclass(frozen=True)
class Profile:
    role: str
    priorities: str
    guidance: str
    categories: tuple[Category, ...]
    mock_rules: tuple[MockRule, ...]  # first match wins


SUPPORT = Profile(
    role="You triage inbound messages for a small operations team.",
    priorities="""\
- urgent: outage, security incident, or money being lost right now
- high: a customer is blocked, or there is a deadline within a day
- medium: needs a reply, but nobody is blocked
- low: informational, or needs no reply""",
    guidance="",
    categories=(
        Category.SUPPORT,
        Category.BILLING,
        Category.SALES,
        Category.BUG,
        Category.SECURITY,
        Category.SPAM,
        Category.OTHER,
    ),
    mock_rules=(
        MockRule(("unsubscribe", "lottery", "crypto giveaway"), Category.SPAM, Priority.LOW),
        MockRule(("breach", "hacked", "phishing"), Category.SECURITY, Priority.URGENT),
        MockRule(("outage", "is down", "500 error"), Category.BUG, Priority.URGENT),
        MockRule(("refund", "invoice", "charged"), Category.BILLING, Priority.HIGH),
        MockRule(("error", "crash", "broken"), Category.BUG, Priority.HIGH),
        MockRule(("pricing", "quote", "demo"), Category.SALES, Priority.MEDIUM),
        MockRule(("help", "how do i", "question"), Category.SUPPORT, Priority.MEDIUM),
    ),
)

PERSONAL = Profile(
    role="You triage the personal email inbox of one person, the user.",
    priorities="""\
- urgent: the user must act today, or an account or money is at risk right now
- high: a real person or organisation needs the user to act within a few days
- medium: deserves a reply or a look, but has no close deadline
- low: newsletters, promotions, receipts and routine notifications""",
    guidance="""\
Marketing often pretends to be urgent: judge what the user really has to do, not the tone. Treat \
unexpected requests for passwords, codes, payments or a click on a link as likely phishing: use \
the category "spam", and say in the summary that it looks suspicious. Spam and phishing always \
get priority "low", however alarming they sound, because the user should ignore them. Use \
"security" for account and sign-in notices that look routine or real, and remind the user to check \
them by opening the site themselves rather than through the email. Bills that are paid \
automatically are "low".
New sign-ins and account changes are at least "medium".
Use "jobs" for job posts, job alerts and recruiters offering a role. Judge them by how well the \
required skills, experience, location and contract fit what the user says about themselves:
- "high": a realistic match that they could get
- "medium": a partial match, or too little is known to tell
- "low": clearly out of reach, such as far more years of experience than they have, or unrelated
Begin the summary with "Good match:", "Possible match:" or "Not a match:" and give the main \
reason. Judge an alert that lists several jobs by the best one, and name that job. Be honest \
rather than encouraging, and do not guess requirements that the email leaves out. Emails about a \
job the user already applied for, such as interviews, offers and rejections, are "work" instead.
You do not know the user's plans or wishes, so suggested_reply must not answer yes or no for them. \
When asked a question only the user can answer, leave the answer itself blank as ___. For example, \
reply to "Can you come on Friday?" with "Thanks for asking! About Friday: ___".
If the email needs no reply, set suggested_reply to exactly "No reply needed."
""",
    categories=(
        Category.PERSONAL,
        Category.WORK,
        Category.JOBS,
        Category.BILLS,
        Category.DELIVERIES,
        Category.SECURITY,
        Category.NEWSLETTERS,
        Category.SPAM,
        Category.OTHER,
    ),
    mock_rules=(
        MockRule(("unsubscribe", "newsletter"), Category.NEWSLETTERS, Priority.LOW),
        MockRule(("new sign-in", "suspicious"), Category.SECURITY, Priority.URGENT),
        MockRule(("invoice", "payment due", "bill"), Category.BILLS, Priority.HIGH),
        MockRule(("is hiring", "job alert"), Category.JOBS, Priority.MEDIUM),
        MockRule(("interview", "meeting", "project"), Category.WORK, Priority.HIGH),
        MockRule(("parcel", "delivery", "shipped"), Category.DELIVERIES, Priority.LOW),
        MockRule(("how are you", "see you", "?"), Category.PERSONAL, Priority.MEDIUM),
    ),
)

PROFILES = {"support": SUPPORT, "personal": PERSONAL}
