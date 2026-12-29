# Library locations

* **Active** is the fastest working disk and authoritative catalog, mounted at
  `/active`.
* **Shelf** is a read/write working disk, mounted at `/home/jkane/books`
  inside the containers. Books can be
  edited, imported, rendered, trained, played, and assembled while on Shelf.
* **Storage** is the read-only archive at `/storage`. Move a book to Active or
  Shelf before editing or processing it.

The Library inventories `/active` only. A physical book directory there is the
catalog entry even when selected asset paths point into Shelf or Storage. A whole-book
move to Shelf or Storage leaves a managed book link under `/active`, so the
catalog remains authoritative and each book appears once. Storage books remain
read-only. Transfers use the CPU Queue, check available space, copy and
hash-verify files, then remove the source. Queued or running work prevents a
move.

**Move to Active** transfers working files while leaving chapter `frames`
directories and chapter MP4 videos on their current Shelf or Storage disk.
The Active chapter contains exact links to those media paths. **Move to Shelf**
or **Move to Storage** consolidates the Active files and external media at the
chosen destination, including Shelf-only assets. Existing files must match;
conflicting copies are retained and reported instead of overwritten. Moves
directly between Shelf and Storage transfer the entire book.

Shelf has the same absolute mount path in the web app, workers, trainer, and
Home. The app maintains validated whole-book links in Active's catalog pointing
to Shelf or Storage. Shelf links are writable; Storage links are read-only.
Split books keep their real book directory in Active and may use links for large
media directories or files. Chapter video generation creates the parallel
Shelf paths and Active links automatically. Arbitrary whole-book links are
rejected.

Existing Shelf and Storage books are added to Active through managed whole-book
links. Author profiles are kept in the shared working catalog, seeded from
Shelf when needed. To rename an author across disks, first move that author's
Shelf or Storage books to Active; this prevents leaving book paths tied to the
old author identity.

All services with the working library need the Shelf mount before Shelf work is
submitted. Changes to mount configuration require container recreation.

## Choosing the disks

By default Shelf and Storage are the `shelf/` and `storage/` folders in the
checkout. To use other disks, set `BOOKADAPTOR_SHELF_DIR` and
`BOOKADAPTOR_STORAGE_DIR` in `.env` to absolute paths of existing folders, then
recreate `home` and the other services. Docker refuses to start a service when a
configured folder is missing, so an unplugged disk is never replaced by an empty
folder.

Inside the containers Shelf is always `/home/jkane/books`, whatever its host
folder. Managed book links store that path, so do not change it.
