"""Plot 14, a small blog. PyBase stores the posts and comments, and its dashboard is where the author writes."""

import re
from collections import Counter
from datetime import datetime
from email.utils import format_datetime
from html import escape
from pathlib import Path

from starlette.responses import FileResponse, HTMLResponse, Response

from pybase import PyBase
from pybase.apis.errors import not_found
from pybase.tools.validation import ValidationError, ValidationErrors

HERE = Path(__file__).parent
app = PyBase(str(HERE / "pb_data"), str(HERE / "migrations"))


@app.on_record_create("posts")
def make_slug(e):
    if not e.record.get("slug"):
        e.record.set("slug", re.sub(r"[^a-z0-9]+", "-", re.sub("['’]", "", e.record.get("title").lower())).strip("-"))
    e.next()


@app.on_record_create("comments")
def no_links(e):
    if re.search(r"https?:|www\.", e.record.get("text"), re.IGNORECASE):
        raise ValidationErrors({"text": ValidationError("validation_link", "Please leave out links, they are mostly spam.")})
    e.next()


def posts():
    """What is published by now. A date in the future publishes a post at that time, without a job."""
    return app.records("posts").all("published != '' && published <= @now", sort="-published")


def day(text):
    return f"{int(text[8:10])} {datetime.fromisoformat(text):%B %Y}"


def cover(post, size):
    # the description of the picture is the title next to it, so screen readers can skip it
    return f'<img src="/api/files/posts/{post.id}/{escape(post.get("cover"))}?thumb={size}" alt="">' if post.get("cover") else ""


def page(title, content):
    return HTMLResponse((HERE / "web" / "page.html").read_text(encoding="utf-8").replace("{title}", escape(title)).replace("{content}", content))


def body(text):
    """Paragraphs with an empty line between them. A line that starts with ## is a heading."""
    parts = (escape(part.strip()) for part in re.split(r"\r?\n\s*\n", text))
    return "".join(f"<h2>{p[3:]}</h2>" if p.startswith("## ") else f"<p>{p}</p>" for p in parts)


@app.router.get("/")
def home(e):
    comments = Counter(c.get("post") for c in app.records("comments").all())

    def teaser(i, post):
        n = comments[post.id]
        return f"""<article><a href="/posts/{post.get("slug")}">{cover(post, "1600x1000" if i == 0 else "800x500")}
            <h2>{escape(post.get("title"))}</h2></a>
            <p>{escape(post.get("summary"))}</p>
            <small>{day(post.get("published"))}{f", {n} comment{'s' * (n > 1)}" if n else ""}</small></article>"""

    return page("Plot 14", f'<main class="home">{"".join(teaser(i, p) for i, p in enumerate(posts()))}</main>')


@app.router.get("/posts/{slug}")
def show(e):
    post = next((p for p in posts() if p.get("slug") == e.request.path_params["slug"]), None)
    if post is None:
        raise not_found()
    return page(f"{post.get('title')} | Plot 14", f"""<main class="post">
        <h1>{escape(post.get("title"))}</h1>
        <p class="summary">{escape(post.get("summary"))}</p>
        <small>{day(post.get("published"))}</small>
        {cover(post, "1600x1000")}
        <div class="body">{body(post.get("body"))}</div>
        <section id="comments" data-post="{post.id}">
            <h2>Comments</h2>
            <ol aria-live="polite"></ol>
            <form>
                <label>Name <input name="name" required maxlength="40" autocomplete="name"></label>
                <label>Comment <textarea name="text" required maxlength="1000" rows="3"></textarea></label>
                <p role="alert"></p>
                <button>Post comment</button>
            </form>
        </section></main><script type="module" src="/comments.js"></script>""")


@app.router.get("/feed.xml")
def feed(e):
    site = str(e.request.base_url).rstrip("/")
    items = "".join(
        f"<item><title>{escape(p.get('title'))}</title><link>{site}/posts/{p.get('slug')}</link>"
        f"<description>{escape(p.get('summary'))}</description><pubDate>{format_datetime(datetime.fromisoformat(p.get('published')))}</pubDate></item>"
        for p in posts()
    )
    head = f"<title>Plot 14</title><link>{site}/</link><description>Notes from an allotment</description>"
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>{head}{items}</channel></rss>', media_type="application/rss+xml")


files = {p.name: p for p in (HERE / "web").iterdir() if p.name != "page.html"}


@app.router.get("/{name}")
def file(e):
    if e.request.path_params["name"] not in files:
        raise not_found()
    return FileResponse(files[e.request.path_params["name"]])


if __name__ == "__main__":
    app.start("127.0.0.1:8092")
