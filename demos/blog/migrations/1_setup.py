"""The collections, the login for the dashboard, and sample posts with comments."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from pybase.tools.filesystem import File

COVERS = Path(__file__).parent.parent / "sample_covers"
DATE = "%Y-%m-%d %H:%M:%S.000Z"

POSTS = [
    ("Leeks don’t mind the frost", "leeks", "2026-12-20 08:30:00.000Z",
     "Everything else on the plot has given up. The leeks are standing there as if it were September.",
     """It was minus six on Friday night. On Saturday the water butt had a lid of ice as thick as my thumb, the last chard lay flat, and I had come for soup.

Leeks are the reason I bother with the plot between November and March. They stay in the ground until I want them. Frost makes them a little sweeter, and nothing eats them once the leek moth is gone.

## Getting them out

When the soil is frozen hard they snap if you pull. I push a fork in a hand’s width away, lean on it until I hear the ground give, and lift the whole clump. Then I trim the roots and the worst of the tops right there, so the mud stays on the plot and not in the kitchen sink.

## What I'd change

I planted them fifteen centimetres apart in June, and that was too close. The row at the end, where I ran out of plants and spaced them wider, has leeks twice as thick. Next year I'm planting fewer.""",
     [("Marek", "Same here. I leave a few in until April and let two of them flower, the bees go mad for it."),
      ("Aunt Jo", "Bring some on Sunday please. I have the potatoes."),
      ("Fenna", "Fifteen worked for me, but I earth them up twice. What variety is this?")]),
    ("Broad beans in November, or not at all", "beans", "2026-11-15 10:00:00.000Z",
     "I sowed two rows before the rain came. In spring they’ll be a month ahead of the blackfly.",
     """My neighbour on plot 15 sows broad beans in March, and by June they are black with aphids. Mine go in during the second week of November. They come up before Christmas, sulk through the winter at the height of a mug, and flower while the blackfly is still asleep.

It only works with a hardy variety. I use Aquadulce, five centimetres deep, a hand apart, in a double row. Mice are the real danger, so there’s a strip of chicken wire over the row until the shoots are through.

## If the winter is bad

Two years ago I lost half of them in February. I filled the gaps with beans I had started in toilet rolls on the windowsill, and by May I couldn’t tell which was which.""",
     [("Tomasz", "Plot 15 here. I read this.")]),
    ("Garlic goes in when the clocks go back", "garlic", "2026-10-25 09:15:00.000Z",
     "Forty cloves, pointed end up, and then nothing to do until July.",
     """Garlic needs a cold spell to split into cloves. Without one you get a single round bulb, which is funny once. So it goes in at the end of October, on the same Sunday every year, because that way I remember.

I break up the best four bulbs from the summer and plant only the fat outer cloves. The thin ones from the middle go into the kitchen. Fifteen centimetres apart, the tip just below the surface, and a net over it for a few weeks, because the blackbirds pull them out to see what they are.

That’s the whole job. It took forty minutes, including the tea.""",
     [("Sam", "The blackbirds! I thought it was the kids."),
      ("Fenna", "Do you water at all in spring?")]),
    ("One squash plant is enough", "squash", "2026-10-04 16:45:00.000Z",
     "I planted three. The shed is full, the hallway is full, and people have stopped answering the door.",
     """Eleven orange ones, six white ones and a green thing that wasn’t on the seed packet. It crossed with something last year, and I'm told I can eat it but may not want to.

## Keeping them

They last until March if the skin is hard. I cut them with a stub of stem as long as a finger, wash off the mud, and leave them on the warm side of the shed for ten days. If my thumbnail still marks the skin, they stay out longer. Anything with a broken stem gets eaten first.

They don’t touch each other on the shelf. One that rots takes its neighbours with it.""",
     [("Aunt Jo", "Two is plenty, thank you. Please don’t leave another one on the step."),
      ("Marek", "Swap you one for a jar of plums.")]),
    ("What beetroot seeds really are", "beetroot", "2026-09-13 11:20:00.000Z",
     "Every seed comes up as three plants. It took me two summers to find out that this isn’t my fault.",
     """What you shake out of the packet isn’t a seed. It’s a dried cluster with two to four seeds in it, and most of them come up. So a tidy row with ten centimetres between the seeds turns into little clumps that push each other sideways.

The books say thin them out. I've stopped. I plant the clusters further apart and leave the clumps alone. The roots shove each other out of the way and come out a bit smaller, just right for one person each.

The striped one in the picture is Chioggia. The rings disappear when you boil it, so eat it raw, sliced thin, with too much lemon.""",
     []),
]


def up(app):
    published = '{0}published != "" && {0}published <= @now'
    app.import_collections([
        {
            "name": "posts", "id": "pbc_posts",
            "listRule": published.format(""), "viewRule": published.format(""),  # the rest only in the dashboard
            "fields": [
                {"name": "title", "type": "text", "required": True, "max": 120, "presentable": True},
                {"name": "slug", "type": "text", "pattern": "^[a-z0-9-]+$", "help": "The address of the post. Leave it empty to make it from the title."},
                {"name": "published", "type": "date", "help": "Empty is a draft. A date in the future publishes the post at that time."},
                {"name": "cover", "type": "file", "maxSelect": 1, "mimeTypes": ["image/png", "image/jpeg", "image/webp"], "thumbs": ["800x500", "1600x1000"]},
                {"name": "summary", "type": "text", "max": 300},
                {"name": "body", "type": "text", "max": 50000, "help": "Leave an empty line between paragraphs. Start a heading with ##."},
            ],
            "indexes": ["CREATE UNIQUE INDEX `idx_posts_slug` ON `posts` (`slug`)"],
        },
        {
            "name": "comments",
            "listRule": published.format("post."), "viewRule": published.format("post."), "createRule": published.format("post."),
            "fields": [
                {"name": "post", "type": "relation", "collectionId": "pbc_posts", "required": True, "cascadeDelete": True},
                {"name": "name", "type": "text", "required": True, "max": 40, "presentable": True},
                {"name": "text", "type": "text", "required": True, "max": 1000},
                {"name": "created", "type": "autodate", "onCreate": True},
            ],
        },
    ])  # fmt: skip
    app.save_settings({"meta": {"appName": "Plot 14"}})
    app.records("_superusers").create({"email": "admin@demo", "password": "pybase123"})  # for this demo only

    def add(title, cover, date, summary, body):
        return app.records("posts").create({"title": title, "published": date, "summary": summary, "body": body, "cover": File.from_path(COVERS / f"{cover}.png")})

    for title, cover, date, summary, body, comments in POSTS:
        post = add(title, cover, date, summary, body)
        for hours, (name, text) in enumerate(comments, 1):
            comment = app.records("comments").create({"post": post.id, "name": name, "text": text})
            written = datetime.fromisoformat(date) + timedelta(hours=5 * hours)
            with app.db.write() as tx:  # the field sets itself to now, so only SQL can change it
                tx.execute("UPDATE comments SET created = ? WHERE id = ?", (written.strftime(DATE), comment.id))
    add("The seed order, and what I’m not buying again", "beans", (datetime.now(UTC) + timedelta(days=3)).strftime(DATE),
        "This one is scheduled. It appears on the blog by itself in three days.", "No more purple carrots.")  # fmt: skip
    app.records("posts").create({"title": "Is the shed roof worth saving?", "summary": "A draft, only visible in the dashboard."})
