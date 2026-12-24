# Files

Records hold files through `file` fields ([field options](Collections.md#fields)). Files are stored on the server's disk, in `pb_data/storage`.

## Upload

Send the record as `multipart/form-data`, with the file under the field's name:

```sh
curl -X POST http://127.0.0.1:8090/api/collections/docs/records \
  -H "Authorization: $TOKEN" \
  -F "title=Report" -F "attachment=@report.pdf"
```

The record holds the **stored name**, not the original one: a cleaned version of it plus a random part, for example `report_k3v9x0a1bq.pdf`.

For a field with `maxSelect > 1`, repeat the key to upload several files. On an update:

| Form key | Effect |
|---|---|
| `attachment` | Replaces the field's files. To keep some of them, send their stored names under the same key, next to the uploads. |
| `attachment+` | Adds files at the end. |
| `+attachment` | Adds files at the start. |
| `attachment-` | Removes files. The value is a stored name. |

To empty the field, send `null`, `""` or `[]` in a JSON body. Replaced and removed files are deleted from the disk, and so are the files of deleted records and collections.

The stored names can also be sent in JSON, but only names the record already has. New files always need an upload.

### Limits

| Error code | When |
|---|---|
| `validation_file_size_limit` | A file is larger than the field's `maxSize` (5 MiB if it isn't set). |
| `validation_too_many_files` | There are more files than `maxSelect` allows. |
| `validation_invalid_mime_type` | The type isn't in the field's `mimeTypes`. |
| `validation_invalid_file` | A plain name was sent that the record doesn't have. |

While the server's disk has less than 200 MB left, requests with new files get 507 `The server has no room left for files.`, so that uploads can't stop other records from being saved. New thumbnails aren't stored then either, and the original image is sent instead.

`mimeTypes` is checked against the file's content, not its name or what the client claims. Common image, audio, video, document, archive and text formats are recognized. Any other file is `application/octet-stream`.

## Download

```http
GET /api/files/{collection}/{recordId}/{filename}
```

`{filename}` is the stored name. Files are public to anyone who knows the full URL, unless the field is [protected](#protected-files).

| Query parameter | Description |
|---|---|
| `thumb` | A [thumbnail](#thumbnails) size. |
| `download` | `1` sends the file as a download, whatever its type. |
| `token` | A file token, for protected files. |

Images (except SVG), audio, video and PDFs open in the browser. Every other type is sent as a download, so an uploaded page or script never runs on your server's address. Scripts are sent as `text/plain`, so a `<script>` tag can't run them either. This means that a website can't load its own scripts from the file storage. Range requests are supported.

Returns 404 if the collection, record or file doesn't exist.

## Thumbnails

`?thumb=` returns a resized copy of a PNG, JPEG, GIF or WebP image. `100x100` always works. Other sizes must be listed in the field's `thumbs` option:

| Format | Result |
|---|---|
| `WxH` | Cropped to fill the box, from the center |
| `WxHt` | Cropped from the top |
| `WxHb` | Cropped from the bottom |
| `WxHf` | Fits inside the box, without cropping |
| `Wx0` | Resized to the width, keeping the proportions |
| `0xH` | Resized to the height, keeping the proportions |

A thumbnail is made on the first request and then kept. WebP thumbnails are returned as PNG. If the size isn't listed, or the file isn't a supported image, the original file is returned.

So that thumbnails can't use up the memory, they are made one at a time, and only of images with at most 25 million pixels. For WebP the limit is 12.5 million, and for JPEG photos 50 million. For thumbnails larger than half of a JPEG, its limit is 25 million too. Larger images are returned as they are.

## Protected files

Set `protected` to `true` on the field to check who downloads its files. The request then needs a file token, and the token's owner must pass the collection's `viewRule`. Otherwise the answer is 404. The `Authorization` header isn't used here, because browsers can't send it for an `<img>`.

```http
POST /api/files/token
```

Requires a logged-in record. Returns a token that is valid for 3 minutes by default (`fileToken.duration` in the [auth options](Collections.md#auth-options)):

```json
{ "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..." }
```

Add it to the file's URL as `?token=...`. Browsers and proxies are told not to keep a copy of a protected file. Other files may be kept for 30 days.

A file token can't be used to log in, and a login token can't be used as a file token.
