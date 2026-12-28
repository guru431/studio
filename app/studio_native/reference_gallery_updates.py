"""Media ownership, gateway reservations and removal."""


def photo_move_to_trash(db, now, image):
    db.execute("UPDATE images SET deleted = ? WHERE id = ?", (now, image))


def media_owned_record(db, media, uid):
    return db.execute("SELECT 1 FROM media WHERE id = ? AND user_id = ?", (media, uid)).fetchone()


def video_move_to_trash(db, now, video):
    db.execute("UPDATE videos SET deleted = ? WHERE id = ?", (now, video))


def video_drop_unbound(db, video):
    db.execute("DELETE FROM videos WHERE id = ? AND gateway_id IS NULL", (video,))


def video_has_reservation(db, gateway):
    return db.execute("SELECT 1 FROM videos WHERE gateway_id = ?", (gateway,)).fetchone()
