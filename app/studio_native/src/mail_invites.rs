//! A failed resend must keep the original invitation. A later revocation or acceptance
//! must win even if SMTP eventually succeeds.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
pub(super) type Previous<'py> = (Obj<'py>, f64, Obj<'py>, Obj<'py>);

fn invitation<'py>(db: &Obj<'py>, id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT * FROM invitations WHERE id=?", (id,))
}

#[pyfunction]
pub(super) fn invite_prepare<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    admin: i64,
    new_token: &Obj<'py>,
    clock: &Obj<'py>,
    new_id: &Obj<'py>,
    lifetime: f64,
) -> PyResult<(Obj<'py>, Previous<'py>)> {
    let email = body.getattr("email")?;
    let mut old = db.one("SELECT * FROM invitations WHERE email=?", (&email,))?;
    if !old.is_none() && !old.get_item("accepted")?.is_none() {
        let id = old.get_item("id")?;
        db.run(
            "UPDATE invitations SET accepted=NULL,user_id=NULL,token_hash=NULL,revoked=NULL,sent=0 \
                WHERE id=?",
            (&id,),
        )?;
        old = invitation(db, &id)?;
    }
    let token = new_token.call0()?;
    let now = clock.call0()?.extract::<f64>()?;
    let previous = if old.is_none() {
        let id = new_id.call1((12,))?;
        db.run("INSERT INTO invitations(id,email,comment,is_admin,invited_by,created,expires) VALUES (?,?,?,?,?,?,?)",
               (&id,email,body.getattr("comment")?,body.getattr("is_admin")?.is_truthy()?,admin,now,now+lifetime))?;
        let none = db.py().None().into_bound(db.py());
        (id, now, none.clone(), none)
    } else {
        (
            old.get_item("id")?,
            now,
            old.get_item("token_hash")?,
            old.get_item("revoked")?,
        )
    };
    Ok((token, previous))
}

#[pyfunction]
pub(super) fn invite_publish<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    admin: i64,
    previous: Previous<'py>,
    digest: &Obj<'py>,
    manual: bool,
    lifetime: f64,
) -> PyResult<Option<Obj<'py>>> {
    let (id, now, prior, revoked) = previous;
    let changed=db.run("UPDATE invitations SET comment=?,is_admin=?,invited_by=?,created=?,expires=?,\
        token_hash=?,revoked=NULL,sent=1,manual=? WHERE id=? AND accepted IS NULL AND token_hash IS ? AND revoked IS ?",
        (body.getattr("comment")?,body.getattr("is_admin")?.is_truthy()?,admin,now,now+lifetime,digest,manual,&id,prior,revoked))?;
    if !changed.getattr("rowcount")?.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(invitation(db, &id)?))
}

#[pyfunction]
pub(super) fn invite_revoke<'py>(db: &Obj<'py>, iid: &Obj<'py>, now: f64) -> PyResult<bool> {
    let changed = db.run(
        "UPDATE invitations SET revoked=?,token_hash=NULL WHERE id=? AND accepted IS NULL \
                        AND revoked IS NULL AND sent=1 AND expires>?",
        (now, iid, now),
    )?;
    if changed.getattr("rowcount")?.is_truthy()? {
        return Ok(true);
    }
    db.run(
        "DELETE FROM invitations WHERE id=? AND (accepted IS NULL OR user_id IS NULL)",
        (iid,),
    )?
    .getattr("rowcount")?
    .is_truthy()
}

#[pyfunction]
pub(super) fn invite_comment<'py>(
    db: &Obj<'py>,
    iid: &Obj<'py>,
    comment: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !db
        .run(
            "UPDATE invitations SET comment=? WHERE id=?",
            (comment, iid),
        )?
        .getattr("rowcount")?
        .is_truthy()?
    {
        return Ok(None);
    }
    Ok(Some(invitation(db, iid)?))
}

#[pyfunction]
fn mail_issue<'py>(
    db: &Obj<'py>,
    uid: i64,
    kind: &str,
    email: &Obj<'py>,
    timing: (f64, f64),
    create: &Obj<'py>,
    target: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    issue_token(
        db,
        uid,
        kind,
        email,
        timing,
        |password| create.call1((password,)),
        || target.call0(),
    )
}

pub(super) fn issue_token<'py>(
    db: &Obj<'py>,
    uid: i64,
    kind: &str,
    email: &Obj<'py>,
    timing: (f64, f64),
    create: impl FnOnce(Obj<'py>) -> PyResult<Obj<'py>>,
    target: impl FnOnce() -> PyResult<Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let (now, seconds) = timing;
    db.run("DELETE FROM email_tokens WHERE expires <= ?", (now,))?;
    let row = db.one(
        "SELECT pw_hash FROM users WHERE id = ? AND disabled=0",
        (uid,),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    let material = create(row.get_item("pw_hash")?)?;
    db.run("INSERT INTO email_tokens(digest,kind,user_id,email,password_stamp,secret_hash,next,created,expires) \
            VALUES (?,?,?,?,?,?,?,?,?)",(material.get_item(1)?,kind,uid,email,material.get_item(2)?,material.get_item(3)?,target()?,now,now+seconds))?;
    Ok(Some(material.get_item(0)?))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(invite_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(invite_publish, m)?)?;
    m.add_function(wrap_pyfunction!(invite_revoke, m)?)?;
    m.add_function(wrap_pyfunction!(invite_comment, m)?)?;
    m.add_function(wrap_pyfunction!(mail_issue, m)?)?;
    Ok(())
}
