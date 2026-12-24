// Drives a running server with the official JS SDK (pinned in package.json).
// Usage: SU_EMAIL=... SU_PASSWORD=... node smoke.mjs http://127.0.0.1:PORT
// pytest's tests/test_sdk.py starts the server and makes the superuser with random credentials.
import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { createServer } from "node:http";
import Client from "pocketbase";

const pb = new Client(process.argv[2]);
const notes = pb.collection("notes");
const random = () => randomBytes(8).toString("hex");

// --- superuser login and setup through the API
const su = await pb.collection("_superusers").authWithPassword(process.env.SU_EMAIL, process.env.SU_PASSWORD);
assert.ok(pb.authStore.isSuperuser);
assert.equal(su.record.email, process.env.SU_EMAIL);
const open = { listRule: "", viewRule: "", createRule: "", updateRule: "", deleteRule: "" };
await pb.collections.create({
  name: "notes", type: "base", ...open,
  fields: [
    { type: "text", name: "title", required: true },
    { type: "number", name: "rank" },
    { type: "select", name: "tags", values: ["a", "b"], maxSelect: 2 },
  ],
});
await pb.collections.create({ name: "locked", type: "base" });
const userEmail = `${random()}@example.com`;
const userPassword = random();
await pb.collection("users").create({ email: userEmail, password: userPassword, passwordConfirm: userPassword });
pb.authStore.clear(); // the rest runs as a guest, then as the user

// --- health
const health = await pb.health.check();
assert.equal(health.code, 200);
assert.deepEqual(health.data, {});

// --- create, view, update
const created = await notes.create({ title: "first", rank: 1, tags: ["a"] });
assert.equal(created.title, "first");
assert.equal(created.collectionName, "notes"); // the SDK's authStore sync relies on these
assert.ok(created.collectionId.startsWith("pbc_"));
assert.equal(created.id.length, 15);

const viewed = await notes.getOne(created.id);
assert.deepEqual(viewed, created);

const updated = await notes.update(created.id, { "rank+": 4, "tags+": "b" });
assert.equal(updated.rank, 5);
assert.deepEqual(updated.tags, ["a", "b"]);

// --- lists: filter (with pb.filter escaping), sort, paging, skipTotal
for (let i = 0; i < 25; i++) await notes.create({ title: `n${i}`, rank: i });
const page = await notes.getList(2, 10, { filter: pb.filter("rank >= {:min}", { min: 3 }), sort: "-rank" });
assert.equal(page.page, 2);
assert.equal(page.perPage, 10);
assert.equal(page.totalItems, 23); // ranks 3..24 plus "first" (rank 5)
assert.equal(page.items[0].rank, 14);

const skipped = await notes.getList(1, 5, { skipTotal: true });
assert.equal(skipped.totalItems, -1);
assert.equal(skipped.totalPages, -1);

const all = await notes.getFullList({ batch: 7, sort: "rank" }); // loops until a short page
assert.equal(all.length, 26);

const first = await notes.getFirstListItem(pb.filter("title = {:t}", { t: "n7" }));
assert.equal(first.rank, 7);

const picked = await notes.getOne(created.id, { fields: "id,title" });
assert.deepEqual(Object.keys(picked).sort(), ["id", "title"]);

// --- errors the SDK surfaces
await assert.rejects(notes.getFirstListItem('title = "missing"'), (e) => e.status === 404);
await assert.rejects(notes.getOne("doesnotexist123"), (e) => e.status === 404);
await assert.rejects(notes.create({ rank: 1 }), (e) => e.status === 400 && e.response.data.title.code === "validation_required");
await assert.rejects(pb.collection("locked").getList(), (e) => e.status === 403);
await assert.rejects(notes.getList(1, 10, { filter: "nope = 1" }), (e) => e.status === 400);

// --- delete
await notes.delete(created.id);
await assert.rejects(notes.getOne(created.id), (e) => e.status === 404);

// --- user login, refresh and rules
const users = pb.collection("users");
const auth = await users.authWithPassword(userEmail, userPassword);
assert.equal(auth.record.email, userEmail);
assert.ok(pb.authStore.isValid);
assert.ok(!pb.authStore.isSuperuser);
const refreshed = await users.authRefresh();
assert.equal(refreshed.record.id, auth.record.id);
assert.equal(pb.authStore.record.id, auth.record.id);
assert.ok(await users.requestVerification(userEmail)); // answered the same with or without an account
assert.ok(await users.requestPasswordReset("nobody@example.com"));
await assert.rejects(users.confirmVerification(pb.authStore.token), (e) => e.status === 400 && e.response.data.token.code.startsWith("validation_"));
const methods = await users.listAuthMethods();
assert.deepEqual(methods.password, { enabled: true, identityFields: ["email"] });
await assert.rejects(pb.collection("locked").getList(), (e) => e.status === 403);
await assert.rejects(users.authWithPassword(userEmail, userPassword + "x"), (e) => e.status === 400);

// --- impersonation, one-time codes and MFA
const boss = new Client(process.argv[2]);
await boss.collection("_superusers").authWithPassword(process.env.SU_EMAIL, process.env.SU_PASSWORD);
const asUser = await boss.collection("users").impersonate(auth.record.id, 60);
assert.equal(asUser.authStore.record.id, auth.record.id);
assert.ok(!asUser.authStore.isSuperuser);
await boss.collections.update("users", { otp: { enabled: true }, mfa: { enabled: true } });
assert.ok((await users.requestOTP("nobody@example.com")).otpId);
await assert.rejects(users.authWithOTP("missing00000000", "12345678"), (e) => e.status === 400);
await assert.rejects(users.authWithPassword(userEmail, userPassword), (e) => e.status === 401 && e.response.mfaId.length === 15);
await boss.collections.update("users", { otp: { enabled: false }, mfa: { enabled: false } });

// --- OAuth2: the SDK's popup login, with a provider in this script and fetch as the browser
const provider = createServer((req, res) => {
  res.setHeader("Content-Type", "application/json");
  const profile = { sub: "acc1", name: "Olga", email: "olga@example.com", email_verified: true };
  res.end(JSON.stringify(req.method === "POST" ? { access_token: "at", token_type: "bearer" } : profile));
});
await new Promise((r) => provider.listen(0, "127.0.0.1", r));
const at = `http://127.0.0.1:${provider.address().port}`;
await boss.collections.update("users", { oauth2: { enabled: true, providers: [
  { name: "oidc", clientId: "id", clientSecret: "secret", authURL: `${at}/auth`, tokenURL: `${at}/token`, userInfoURL: `${at}/user` },
] } });
const visitor = new Client(process.argv[2]);
const viaPopup = () => visitor.collection("users").authWithOAuth2({
  provider: "oidc",
  urlCallback: async (url) => {
    const query = new URL(url).searchParams;
    await fetch(`${query.get("redirect_uri")}?state=${query.get("state")}&code=abc`, { redirect: "manual" });
  },
});
const joined = await viaPopup();
assert.equal(joined.record.name, "Olga");
assert.ok(joined.meta.isNew && joined.record.verified && visitor.authStore.isValid);
assert.equal((await viaPopup()).record.id, joined.record.id);
const linked = await visitor.collection("_externalAuths").getFullList();
assert.deepEqual(linked.map((l) => [l.provider, l.providerId]), [["oidc", "acc1"]]);
provider.close();

// --- files: upload, replace, fetch through the SDK's URLs, protected files
const setup = new Client(process.argv[2]);
await setup.collection("_superusers").authWithPassword(process.env.SU_EMAIL, process.env.SU_PASSWORD);
await setup.collections.create({
  name: "docs", type: "base", ...open, viewRule: "@request.auth.id != ''",
  fields: [
    { type: "text", name: "title" },
    { type: "file", name: "files", maxSelect: 3 },
    { type: "file", name: "secret", protected: true },
  ],
});
const docs = setup.collection("docs");
const blob = (text) => new File([text], "My Report.txt", { type: "text/plain" });
const doc = await docs.create({ title: "d", files: [blob("one"), blob("two")], secret: blob("hidden") });
assert.equal(doc.files.length, 2);
assert.match(doc.files[0], /^my_report_[a-z0-9]{10}\.txt$/);
assert.equal(await (await fetch(setup.files.getURL(doc, doc.files[1]))).text(), "two");
const changed = await docs.update(doc.id, { "files+": blob("three"), "files-": doc.files[0] });
assert.equal(changed.files.length, 2);
assert.equal(changed.files[0], doc.files[1]);
assert.equal((await fetch(setup.files.getURL(doc, doc.files[0]))).status, 404);
assert.equal((await fetch(setup.files.getURL(doc, doc.secret))).status, 404);
const token = await setup.files.getToken();
assert.equal(await (await fetch(setup.files.getURL(doc, doc.secret, { token }))).text(), "hidden");

// --- views and collections import
const sample = await setup.send("/api/collections/meta/dry-run-view", { method: "POST", body: { query: "select id, title from docs" } });
assert.deepEqual(sample.fields.map((f) => [f.name, f.type]), [["id", "text"], ["title", "text"]]);
assert.equal(sample.sample[0].title, "d");
await setup.collections.create({ name: "titles", type: "view", listRule: "", viewRule: "", viewQuery: "select id, id as doc, title, files from docs" });
const [row] = await pb.collection("titles").getFullList();
assert.deepEqual([row.id, row.doc, row.title, row.files], [doc.id, doc.id, "d", changed.files]);
assert.equal(await (await fetch(setup.files.getURL(row, row.files[0]))).text(), "two");
const everything = await setup.collections.getFullList();
await setup.collections.import([...everything, { name: "imported", fields: [{ name: "a", type: "text" }] }]);
assert.ok((await setup.collections.getOne("imported")).id);
assert.equal((await setup.collection("docs").getOne(doc.id)).title, "d");

// --- batch: off by default, then all or nothing
const send = (...titles) => {
  const batch = setup.createBatch();
  for (const title of titles) batch.collection("notes").create({ title });
  return batch;
};
await assert.rejects(send("b1").send(), (e) => e.status === 403);
await setup.settings.update({ batch: { enabled: true } });
const batch = send("b1");
batch.collection("docs").create({ title: "from batch", files: [blob("in batch")] });
batch.collection("docs").upsert({ id: doc.id, title: "upserted" });
batch.collection("docs").delete(doc.id);
const results = await batch.send();
assert.deepEqual(results.map((r) => r.status), [200, 200, 200, 204]);
assert.equal(results[2].body.title, "upserted");
assert.equal(await (await fetch(setup.files.getURL(results[1].body, results[1].body.files[0]))).text(), "in batch");
await assert.rejects(send("b2", "").send(), (e) => e.status === 400 && e.response.data.requests["1"].response.data.title.code === "validation_required");
await assert.rejects(notes.getFirstListItem('title = "b2"'), (e) => e.status === 404);

// --- realtime: a guest sees public changes as they happen, and nothing from a superuser-only collection
pb.authStore.clear();
const events = [];
await notes.subscribe("*", (e) => events.push(`${e.action}:${e.record.title}`));
const lockedEvents = [];
await pb.collection("locked").subscribe("*", (e) => lockedEvents.push(e));
const admin = new Client(process.argv[2]);
await admin.collection("_superusers").authWithPassword(process.env.SU_EMAIL, process.env.SU_PASSWORD);
assert.equal((await admin.health.check()).data.canBackup, true);
const live = await notes.create({ title: "live" });
await notes.update(live.id, { title: "live2" });
await notes.delete(live.id);
await admin.collection("locked").create({});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
for (let i = 0; i < 250 && events.length < 3; i++) await sleep(20);
assert.deepEqual(events, ["create:live", "update:live2", "delete:live2"]);
await sleep(200);
assert.equal(lockedEvents.length, 0);
await pb.realtime.unsubscribe();

// --- scheduled jobs
const jobs = await admin.crons.getFullList();
assert.ok(jobs.every((j) => j.id && j.expression));
if (jobs.length) await admin.crons.run(jobs[0].id);
await assert.rejects(admin.crons.run("missing"), (e) => e.status === 404);
await assert.rejects(pb.crons.getFullList(), (e) => e.status === 401);

// --- backups
await admin.backups.create("smoke.zip");
await assert.rejects(admin.backups.create("smoke.zip"), (e) => e.status === 400 && e.response.data.name.code === "validation_backup_name_exists");
const backupUrl = admin.backups.getDownloadURL(await admin.files.getToken(), "smoke.zip");
const zip = await (await fetch(backupUrl)).blob();
assert.equal((await admin.backups.getFullList())[0].size, zip.size);
await admin.backups.upload({ file: new File([zip], "copy.zip") });
assert.deepEqual((await admin.backups.getFullList()).map((b) => b.key), ["copy.zip", "smoke.zip"]);
for (const key of ["copy.zip", "smoke.zip"]) await admin.backups.delete(key);
assert.deepEqual(await admin.backups.getFullList(), []);
await assert.rejects(pb.backups.create("x.zip"), (e) => e.status === 401);

// --- logs
await assert.rejects(admin.send("/api/logs-smoke-missing", {}), (e) => e.status === 404);
let entries = { items: [] };
for (let i = 0; i < 250 && !entries.items.length; i++) {
  await sleep(40); // the logs are written in groups
  entries = await admin.logs.getList(1, 5, { filter: 'data.url = "/api/logs-smoke-missing"' });
}
const entry = entries.items[0];
assert.equal(entry.level, 8);
assert.equal(entry.data.status, 404);
assert.equal((await admin.logs.getOne(entry.id)).message, entry.message);
assert.ok((await admin.logs.getStats({ filter: "level = 8" })).every((s) => s.total > 0 && s.date.endsWith(":00:00.000Z")));
await assert.rejects(pb.logs.getList(), (e) => e.status === 401);

// --- webhook deliveries: the SDK has no method for them
assert.deepEqual((await admin.send("/api/webhooks/deliveries", {})).items, []);

// --- restore: the server restarts with the data of the backup
await admin.settings.update({ meta: { appName: "before" } });
await admin.backups.create("restore.zip");
await admin.settings.update({ meta: { appName: "after" } });
await assert.rejects(admin.backups.restore("missing.zip"), (e) => e.status === 400);
await admin.backups.restore("restore.zip");
let appName = "";
for (let i = 0; i < 250 && appName !== "before"; i++) {
  await sleep(40);
  appName = await admin.settings.getAll().then((s) => s.meta.appName, () => ""); // refused while it restarts
}
assert.equal(appName, "before");
assert.equal((await admin.backups.getFullList()).length, 1);

// --- SQL
await admin.collection("notes").create({ title: "by sql", rank: 3 });
const found = await admin.sql.run("select title, rank from notes where title = 'by sql'");
assert.deepEqual([found.columns.map((c) => c.name), found.rows], [["title", "rank"], [["by sql", "3"]]]);
assert.equal((await admin.sql.run("delete from notes where title = 'by sql'")).affectedRows, 1);
await assert.rejects(admin.sql.run("drop table notes"), (e) => e.status === 400);
await assert.rejects(pb.sql.run("select 1"), (e) => e.status === 401);

console.log("sdk smoke: ok");
