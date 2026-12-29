# Sharing books

`./bookadaptor save-book` writes one book into a folder of your own git
repository. `./bookadaptor load-book` adds a saved book to a library.

    ./bookadaptor save-book "Aesop" "Fables" ~/my-books/fables --license CC-BY-4.0
    ./bookadaptor load-book ~/their-books/fables

Use the author and book folder names from `active/`. The folder can be anywhere
in your repository, because `book.json` names the author and title. Commit and
push it yourself. Saving again updates the folder, removes files that the book no
longer uses, and leaves unchanged files alone. `--chapters 1-3,8` saves only some
chapters.

## What is saved

- From the database: chapters, paragraphs, phrases, images, scenes, sounds,
  characters and voice settings, with their IDs.
- From `config.json`: only the fields in `CONFIG_FIELDS` in
  `src/artifact_editor/share/package.py`. The command lists what it left out. Add
  a field there when a new book setting should be shared.
- Files that the book uses. Rejected images, rendered frames, finished videos,
  LoRAs and source recordings are not included.

The command lists files that the book needs but that are missing. It stops if a
private key from `config.json` appears anywhere else in the book, or if a file is
over GitHub's 100 MB limit.

## What loading does

Loading checks every file against its recorded SHA-256 and adds the book in one
step, or not at all. It never changes a book that is already in the library. Use
`--as "Another title"` to load a second copy.

Load books only from people you trust. File names, settings and database fields
are checked, but the book's text and LaTeX are used by the app as they are.
