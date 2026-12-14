# Magik Text Save

Extract this folder into ComfyUI/custom_nodes/ and restart ComfyUI.
Find **Magik Text Save 📝** under **Magik/IO**.

Writes one text string to disk as an output node. Connect any STRING source (a
prompt, caption, or JSON dump), choose the folder and filename, and the file lands
under ComfyUI's `output/` tree. The text and the written path are also passed on as
outputs, so the save can sit inline in a workflow.

With the default widgets, a run writes to `ComfyUI/output/<YYYY-MM-DD>/ComfyUI.txt`.

- **text** (STRING, multiline): the content to save.
- **output_path** (STRING, default `[time(%Y-%m-%d)]`): folder; tokens are parsed,
  relative paths resolve under ComfyUI's `output/` dir, and `none` / `.` / empty use
  that dir directly. The folder is created if missing.
- **filename** (STRING, default `ComfyUI`): also token-parsed.
- **extension** (combo `txt` / `json` / `none`, default `txt`): `none` writes the file
  without an extension; a value outside the allowed `.txt`/`.json` list falls back to
  `.txt` with a console warning.
- **overwrite** (boolean, default off): when off, name collisions auto-number to
  `name_1`, `name_2`, ... before the extension.
- Tokens (in filename and path): `[time]` (unix epoch), `[time(STRFTIME)]`
  (e.g. `[time(%Y-%m-%d)]`), `[hostname]`, `[user]`.
- Outputs: **text** (pass-through) and **files** (full saved path; empty string if the
  save failed). Directory-creation or write errors are logged to the console instead
  of crashing the queue, and the node still outputs its text.
- The node shows a text preview on the canvas via the built-in backend `PreviewText`
  UI; there is no separate frontend JavaScript.

No extra dependencies.
