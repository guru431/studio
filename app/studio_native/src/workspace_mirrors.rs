//! Права владельца и переходы между поиском копии, сверкой, передачей и сменой папки.
use crate::{
    copies::{copy_catalog, copy_identity},
    manifest::portable_entries,
    mirror_catalog::{mirror_get_copy, mirror_transfer_config},
    mirror_operations::{
        mirror_after_work, mirror_agent_record, mirror_compare_scope, mirror_is_busy,
        mirror_owned_copy, mirror_pair_access, mirror_target_id, mirror_update_folder,
        mirror_validate_policy,
    },
    mirror_sync::{
        MirrorTransfer, mirror_begin_manual, mirror_destination_valid, mirror_record_sync,
        mirror_resolution,
    },
    mirror_tasks::{
        mirror_attach, mirror_discovery, mirror_forget_results, mirror_reminder, mirror_tree_plan,
    },
    mirror_transfer::{mirror_auto_action, mirror_same_address},
    mirror_validation::mirror_attach_target,
    mirror_view::{copy_matches, mirror_exclusions},
    project_state::mirror_source_info,
    sqlite::{Obj, write},
    workspace_previews::denied,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Jobs<'py> = (Dict<'py>, Dict<'py>);
type Exclusions = (Vec<String>, Option<Vec<String>>);
type Preview<'py> = (&'static str, Dict<'py>, bool);

#[pyclass(frozen)]
struct WorkspaceMirrors {
    refuse: Py<PyAny>,
    gone: Py<PyAny>,
    invalid: Py<PyAny>,
    http: Py<PyAny>,
    changed: String,
    busy: String,
    project: String,
    destination: String,
    reenter: String,
}

impl WorkspaceMirrors {
    // Все изменения группы проходят через BEGIN IMMEDIATE. Исключения могут
    // объединяться и при смене адреса, и при восстановлении старой копии.
    fn transaction<T>(&self, db: &Obj<'_>, action: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
        let py = db.py();
        match write(db, true, action) {
            Err(error)
                if error.matches(
                    py,
                    py.import("mirror_groups")?.getattr("TooManyExclusions")?,
                )? =>
            {
                Err(denied(
                    self.refuse.bind(py),
                    409,
                    "patterns",
                    "после объединения больше 64 исключений или шаблонов",
                ))
            }
            result => result,
        }
    }

    fn conflict(&self, py: Python<'_>) -> PyErr {
        denied(self.refuse.bind(py), 409, "conflict", &self.changed)
    }
    fn occupied(&self, py: Python<'_>) -> PyErr {
        denied(self.refuse.bind(py), 409, "busy", &self.busy)
    }
    fn bad_project(&self, py: Python<'_>) -> PyErr {
        denied(self.refuse.bind(py), 502, "bridge", &self.project)
    }
    fn existing<T>(&self, py: Python<'_>, value: Option<T>) -> PyResult<T> {
        match value {
            Some(result) => Ok(result),
            None => Err(PyErr::from_value(self.gone.bind(py).call0()?)),
        }
    }
    fn valid<T>(&self, py: Python<'_>, result: PyResult<T>) -> PyResult<T> {
        result.map_err(|e| {
            if e.is_instance_of::<PyValueError>(py) {
                self.bad_project(py)
            } else {
                e
            }
        })
    }
}

#[pymethods]
impl WorkspaceMirrors {
    #[new]
    fn new(
        refuse: Py<PyAny>,
        gone: Py<PyAny>,
        invalid: Py<PyAny>,
        http: Py<PyAny>,
        words: (String, String, String, String, String),
    ) -> Self {
        let (changed, busy, project, destination, reenter) = words;
        Self {
            refuse,
            gone,
            invalid,
            http,
            changed,
            busy,
            project,
            destination,
            reenter,
        }
    }

    fn guard(
        &self,
        request: &Obj<'_>,
        aid: i64,
        pid: &Obj<'_>,
        background: bool,
        owner: &Obj<'_>,
        code: &Obj<'_>,
    ) -> PyResult<()> {
        owner.call1((request, aid))?;
        if !pid.is_none() {
            code.call_method1("check_pid", (pid,))?;
        }
        let digest = request.getattr("state")?.getattr("digest")?;
        if !code
            .call_method1("_session_open", (digest, background))?
            .is_truthy()?
        {
            return Err(denied(
                self.refuse.bind(request.py()),
                409,
                "closed",
                "Сеанс Студии закрыт",
            ));
        }
        if pid.is_none() {
            code.call_method1("require_capability", (aid, "project_mirror"))?;
        }
        Ok(())
    }

    fn pair<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        aid: i64,
        pid: &Obj<'py>,
        cid: i64,
        owner: &Obj<'py>,
    ) -> PyResult<Pair<'py>> {
        self.existing(
            db.py(),
            mirror_pair_access(db, request, aid, pid, cid, owner)?,
        )
    }

    fn owned<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        cid: i64,
        owner: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        self.existing(
            db.py(),
            mirror_owned_copy(db, request, cid, owner, self.http.bind(db.py()))?,
        )
    }

    fn agent<'py>(&self, db: &Obj<'py>, aid: &Obj<'py>) -> PyResult<Obj<'py>> {
        let row = mirror_agent_record(db, aid, false)?;
        if row.is_none() {
            return Err(denied(
                self.refuse.bind(db.py()),
                404,
                "not_found",
                "компьютер не найден",
            ));
        }
        Ok(row)
    }

    fn available(&self, row: &Obj<'_>, transfers: &Dict<'_>, results: &Dict<'_>) -> PyResult<()> {
        if mirror_is_busy(row, transfers, results)? {
            return Err(self.occupied(row.py()));
        }
        Ok(())
    }

    fn location<'py>(&self, row: &Obj<'py>, read: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = row.py();
        match read.call1((row,)) {
            Err(e) if e.is_instance(py, self.invalid.bind(py)) => {
                Err(denied(self.refuse.bind(py), 409, "reenter", &self.reenter))
            }
            result => result,
        }
    }

    fn identity<'py>(&self, data: &Obj<'py>) -> PyResult<Dict<'py>> {
        self.valid(data.py(), copy_identity(data))?
            .ok_or_else(|| self.bad_project(data.py()))
    }

    fn project<'py>(&self, target: &Obj<'py>) -> PyResult<Obj<'py>> {
        mirror_target_id(target)?.ok_or_else(|| {
            denied(
                self.refuse.bind(target.py()),
                502,
                "bridge",
                &self.destination,
            )
        })
    }

    fn resolve<'py>(
        &self,
        db: &Obj<'py>,
        row: &Obj<'py>,
        op: &str,
        data: &Obj<'py>,
        place: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let py = db.py();
        let update = if op == "mirror_identity" {
            self.identity(data)?
        } else {
            obj!(py,"project"=>self.project(data)?)
        };
        match self.transaction(db, || mirror_resolution(db, row, &update, place)) {
            Err(e)
                if e.is_instance_of::<PyValueError>(py) && e.value(py).to_string() == "changed" =>
            {
                Err(self.conflict(py))
            }
            result => result,
        }
    }

    fn source<'py>(&self, data: &Dict<'py>) -> PyResult<Pair<'py>> {
        self.valid(data.py(), mirror_source_info(data))
    }

    fn listing_failure<'py>(
        &self,
        db: &Obj<'py>,
        aid: &Obj<'py>,
        error: &Obj<'py>,
        old: &Obj<'py>,
        groups: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let detail = error.getattr("detail")?;
        if detail.call_method1("get", ("code",))?.ne("busy")?
            || detail.call_method1("get", ("message",))?.ne(old)?
            || groups.call1((aid,))?.is_truthy()?
        {
            return Ok(error.clone());
        }
        let name = mirror_agent_record(db, aid, true)?.get_item(0)?;
        self.refuse.bind(db.py()).call1((
            409,
            "unsupported",
            format!(
                "Обновите мост на компьютере «{name}», чтобы он пропускал открытые базы SQLite"
            ),
        ))
    }

    fn needs_address(&self, row: &Obj<'_>, links: &Dict<'_>, groups: &Obj<'_>) -> PyResult<bool> {
        if !row.get_item("root")?.is_none() {
            return Ok(false);
        }
        let aid = row.get_item("agent")?;
        let refuse = self.refuse.bind(row.py());
        if !links.contains(&aid)? {
            return Err(denied(refuse, 409, "offline", "компьютер не на связи"));
        }
        if !groups.call1((aid,))?.is_truthy()? {
            return Err(denied(
                refuse,
                409,
                "unsupported",
                "Обновите мост на компьютере копии",
            ));
        }
        Ok(true)
    }

    fn discover<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        target: (i64, Obj<'py>, Obj<'py>),
        links: &Dict<'py>,
        checks: Triple<'py>,
    ) -> PyResult<Option<Bound<'py, PyTuple>>> {
        let (aid, pid, destination) = target;
        let (guard, owner, capable) = checks;
        guard.call1((request, aid, &pid))?;
        if !destination.is_none() {
            owner.call1((request, &destination))?;
        }
        if !links.contains(aid)? {
            return Err(denied(
                self.refuse.bind(db.py()),
                409,
                "offline",
                "компьютер не на связи",
            ));
        }
        if !capable.call1((aid,))?.is_truthy()? {
            return Ok(None);
        }
        let uid = request
            .getattr("state")?
            .getattr("user")?
            .getattr("id")?
            .extract()?;
        mirror_discovery(db, uid, aid, &pid, &destination).map(Some)
    }

    fn preview_request<'py>(&self, row: &Obj<'py>, location: &Obj<'py>) -> PyResult<Preview<'py>> {
        let py = row.py();
        let project = row.get_item("project")?;
        if project.is_truthy()? {
            Ok((
                "mirror_scan",
                obj!(py,"project"=>project,"passive"=>true),
                false,
            ))
        } else {
            let name = location.call1((row,))?.get_item("name")?;
            Ok((
                "mirror_destination",
                obj!(py,"root"=>row.get_item("root")?,"name"=>name,"passive"=>true),
                true,
            ))
        }
    }

    fn preview_source<'py>(
        &self,
        agent: &Obj<'py>,
        response: &Obj<'py>,
        destination: bool,
        links: &Dict<'py>,
        checks: Pair<'py>,
    ) -> PyResult<Option<(Obj<'py>, bool)>> {
        if destination {
            checks.0.call1((agent, self.project(response)?))?;
        }
        let Some(link) = links.get_item(agent)? else {
            return Ok(None);
        };
        if !link.is_truthy()? || response.call_method1("get", ("entries",))?.is_none() {
            return Ok(None);
        }
        let windows = link
            .getattr("hello")?
            .call_method1("get", ("platform",))?
            .eq("win32")?;
        Ok(Some((checks.1.call1((response,))?, windows)))
    }

    fn failed(
        &self,
        progress: &Dict<'_>,
        pair: Pair<'_>,
        error: &Obj<'_>,
        automatic: bool,
        logger: &Obj<'_>,
    ) -> PyResult<()> {
        let py = progress.py();
        let detail = if error.is_none() {
            obj!(py,"code"=>"mirror","message"=>"Синхронизация прервана").into_any()
        } else if error.is_instance(self.http.bind(py))? {
            error.getattr("detail")?
        } else {
            let label = if automatic {
                "зеркало %d→%d после хода: %s"
            } else {
                "зеркало %d→%d: %s"
            };
            logger.call_method1(
                "warning",
                (
                    label,
                    pair.0.get_item("id")?,
                    pair.1.get_item("id")?,
                    error.get_type().name()?,
                ),
            )?;
            obj!(py,"code"=>"mirror","message"=>"Не удалось синхронизировать зеркало").into_any()
        };
        progress.set_item("state", "failed")?;
        progress.set_item("error", detail)
    }

    fn match_folders(
        &self,
        items: &Bound<'_, PyList>,
        response: &Obj<'_>,
        error: &Obj<'_>,
    ) -> PyResult<()> {
        if error.is_none() {
            return copy_matches(items, &response.call_method1("get", ("items",))?);
        }
        let code = error.getattr("detail")?.call_method1("get", ("code",))?;
        if matches!(
            code.extract::<&str>().ok(),
            Some("closed" | "pin_locked" | "offline")
        ) {
            return Err(PyErr::from_value(error.clone()));
        }
        Ok(())
    }

    fn folder_results<'py>(
        &self,
        request: &Obj<'py>,
        cid: i64,
        row: &Obj<'py>,
        items: &Obj<'py>,
        complete: bool,
        checks: Triple<'py>,
    ) -> PyResult<Dict<'py>> {
        let (owned, session, verify) = checks;
        owned.call1((request, cid))?;
        let digest = request.getattr("state")?.getattr("digest")?;
        if !session.call1((digest,))?.is_truthy()? {
            return Err(denied(
                self.refuse.bind(request.py()),
                409,
                "closed",
                "Сеанс Студии закрыт",
            ));
        }
        verify.call1((row,))?;
        Ok(obj!(request.py(),"items"=>items,"complete"=>complete))
    }

    fn catalog<'py>(&self, data: &Obj<'py>) -> PyResult<(Dict<'py>, bool)> {
        self.valid(data.py(), copy_catalog(data))
    }

    fn portable<'py>(
        &self,
        entries: &Dict<'py>,
        platform: &str,
        source_platform: &str,
    ) -> PyResult<Dict<'py>> {
        let py = entries.py();
        match portable_entries(entries, platform, source_platform) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => Err(denied(
                self.refuse.bind(py),
                409,
                "conflict",
                "в проекте есть пути, различающиеся только регистром",
            )),
            result => result,
        }
    }

    fn scope<'py>(
        &self,
        mine: &Obj<'py>,
        other: &Obj<'py>,
        target: &Obj<'py>,
        to: &Obj<'py>,
        links: &Dict<'py>,
        checks: Pair<'py>,
    ) -> PyResult<Four<'py>> {
        let py = mine.py();
        match mirror_compare_scope(mine, other, target, to, links, checks) {
            Err(e)
                if e.is_instance_of::<PyValueError>(py) && e.value(py).to_string() == "offline" =>
            {
                Err(denied(
                    self.refuse.bind(py),
                    409,
                    "offline",
                    "компьютер не на связи",
                ))
            }
            result => result,
        }
    }

    fn verify(&self, db: &Obj<'_>, row: &Obj<'_>) -> PyResult<()> {
        let latest = mirror_get_copy(db, row.get_item("id")?.extract()?, false)?;
        if !mirror_same_address(row, &latest)? {
            return Err(self.conflict(db.py()));
        }
        Ok(())
    }

    fn compared<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        pair: Pair<'py>,
        background: bool,
        mut comparison: PyRefMut<'py, MirrorComparison>,
        project: &Obj<'py>,
    ) -> PyResult<()> {
        let (mine, other) = pair;
        let app = db.py().import("project_mirrors")?;
        app.call_method1(
            "_owner",
            (
                request,
                mine.get_item("agent")?,
                mine.get_item("project")?,
                background,
            ),
        )?;
        self.verify(db, &mine)?;
        self.verify(db, &other)?;
        if !other.get_item("project")?.eq(project)? {
            self.transaction(db, || {
                comparison.locate(&app.getattr("mirror_groups")?, project)
            })?;
        }
        Ok(())
    }

    fn save_pair<'py>(
        &self,
        db: &Obj<'py>,
        ids: (i64, i64),
        prepared: (Option<Bound<'py, PyTuple>>, Bound<'py, PyTuple>),
        settings: (Obj<'py>, bool, Obj<'py>),
        addresses: &Obj<'py>,
    ) -> PyResult<bool> {
        let app = db.py().import("project_mirrors")?;
        self.transaction(db, || {
            let saved = mirror_record_sync(
                db,
                ids,
                prepared,
                settings,
                addresses,
                &app.getattr("_check_address")?,
                &app.getattr("mirror_groups")?,
            )?;
            Ok(saved.is_some())
        })
    }

    fn transfer<'py>(
        &self,
        comparison: &Obj<'py>,
        selected: &Obj<'py>,
        select: &Obj<'py>,
        chunk: u64,
    ) -> PyResult<MirrorTransfer> {
        let py = comparison.py();
        match MirrorTransfer::new(comparison, selected, select, chunk) {
            Err(e) if e.is_instance_of::<PyValueError>(py) && e.value(py).to_string() == "plan" => {
                Err(denied(
                    self.refuse.bind(py),
                    409,
                    "conflict",
                    "проект или зеркало изменились — обновите сравнение",
                ))
            }
            result => result,
        }
    }

    fn chunks<'py>(
        &self,
        reads: &Bound<'py, PyList>,
        data: &Dict<'py>,
    ) -> PyResult<(Obj<'py>, usize)> {
        let py = reads.py();
        match MirrorTransfer::chunks(reads, data) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => Err(denied(
                self.refuse.bind(py),
                502,
                "bridge",
                "мост вернул неверный блок файла",
            )),
            result => result,
        }
    }

    fn application<'py>(
        &self,
        transfer: &MirrorTransfer,
        comparison: &Obj<'py>,
        latest: &Obj<'py>,
        entries: &Obj<'py>,
        portable: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        transfer
            .application(comparison, latest, entries, portable)?
            .ok_or_else(|| {
                denied(
                    self.refuse.bind(latest.py()),
                    409,
                    "conflict",
                    "исходный проект изменился во время передачи — обновите сравнение",
                )
            })
    }

    fn attach<'py>(
        &self,
        groups: &Obj<'py>,
        source: (i64, Obj<'py>, Obj<'py>, Option<Dict<'py>>),
        target: Triple<'py>,
        helpers: Pair<'py>,
        transfers: &Dict<'py>,
        log: &Obj<'py>,
    ) -> PyResult<(i64, i64, Option<i64>)> {
        let params = (helpers.0, helpers.1, self.refuse.bind(groups.py()).clone());
        let (ids, merged, changed, grp) = mirror_attach(
            groups,
            source,
            target,
            params,
            transfers,
            (&self.changed, &self.busy),
        )?;
        let words = if merged {
            "зеркало: группа %d слита с %d"
        } else {
            "зеркало: копия %d в группе %d"
        };
        log.call_method1("info", (words, changed, grp))?;
        Ok(ids)
    }

    fn add_copy<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        source: Pair<'py>,
        found: Option<Dict<'py>>,
        body: &Obj<'py>,
        destination: (Obj<'py>, bool),
    ) -> PyResult<Obj<'py>> {
        let py = db.py();
        let app = py.import("project_mirrors")?;
        let groups = app.getattr("mirror_groups")?;
        let (aid, pid) = source;
        let (project, folder) = mirror_attach_target(
            &destination.0,
            body,
            destination.1,
            &app.getattr("_private_destination")?,
            self.refuse.bind(py),
            &self.destination,
        )?;
        app.call_method1("_owner", (request, &aid, &pid))?;
        let uid = request
            .getattr("state")?
            .getattr("user")?
            .getattr("id")?
            .extract()?;
        let log = app.getattr("log")?;
        let result = self.transaction(db, || {
            self.attach(
                &groups,
                (uid, aid, pid, found),
                (body.clone(), project, folder),
                (app.getattr("_at")?, app.getattr("_named")?),
                app.getattr("TRANSFERS")?.cast()?,
                &log,
            )
        });
        let (selected, current, previous) = match result {
            Err(e) if e.matches(py, py.import("sqlite3")?.getattr("IntegrityError")?)? => {
                return Err(denied(
                    self.refuse.bind(py),
                    409,
                    "exists",
                    "эта папка уже назначена зеркалом",
                ));
            }
            other => other?,
        };
        if let Some(old) = previous {
            mirror_forget_results(db, app.getattr("RESULTS")?.cast()?, None)?;
            log.call_method1(
                "info",
                ("зеркало: прежняя копия %d заменена %d", old, current),
            )?;
        }
        app.call_method1(
            "_item",
            (
                groups.call_method1("get", (current,))?,
                app.call_method1("_copy", (selected,))?,
            ),
        )
    }

    fn remove_copy(&self, db: &Obj<'_>, row: &Obj<'_>, from_list: bool) -> PyResult<()> {
        let app = db.py().import("project_mirrors")?;
        let jobs = app.getattr("RESULTS")?.cast_into::<PyDict>()?;
        self.available(row, app.getattr("TRANSFERS")?.cast()?, &jobs)?;
        let id = row.get_item("id")?;
        self.transaction(db, || {
            app.getattr("mirror_groups")?.call_method1("remove", (&id,))
        })?;
        mirror_forget_results(db, &jobs, None)?;
        let message = if from_list {
            "зеркало: копия %d отвязана из общего списка"
        } else {
            "зеркало: копия %d отвязана"
        };
        app.getattr("log")?.call_method1("info", (message, id))?;
        Ok(())
    }

    fn exclusions(&self, body: &Obj<'_>, limit: usize, bad_path: &str) -> PyResult<Exclusions> {
        let py = body.py();
        let validate = || {
            mirror_exclusions(
                body.getattr("exclude")?.extract()?,
                body.getattr("patterns")?.extract()?,
                limit,
            )
        };
        validate().map_err(|e| {
            if !e.is_instance_of::<PyValueError>(py) {
                return e;
            }
            let (code, message) = match e.value(py).to_string().as_str() {
                "path" => ("path", bad_path),
                "git" => ("invalid", "каталог .git переносится целиком"),
                _ => ("invalid", "недопустимый шаблон исключения"),
            };
            denied(self.refuse.bind(py), 422, code, message)
        })
    }

    fn check_policy<'py>(
        &self,
        db: &Obj<'py>,
        grp: i64,
        transfers: &Dict<'py>,
        policy: Pair<'py>,
        names: Pair<'py>,
        require: &Obj<'py>,
    ) -> PyResult<()> {
        if !mirror_validate_policy(db, grp, transfers, policy, names, require)? {
            return Err(self.occupied(db.py()));
        }
        Ok(())
    }

    fn save_exclusions<'py>(
        &self,
        db: &Obj<'py>,
        source: Pair<'py>,
        grp: i64,
        policy: Pair<'py>,
    ) -> PyResult<Obj<'py>> {
        let app = db.py().import("project_mirrors")?;
        let groups = app.getattr("mirror_groups")?;
        self.check_policy(
            db,
            grp,
            app.getattr("TRANSFERS")?.cast()?,
            policy.clone(),
            (app.getattr("EXCLUDE_CAP")?, app.getattr("PATTERNS_CAP")?),
            &app.getattr("code")?.getattr("require_capability")?,
        )?;
        self.transaction(db, || {
            let current = groups.call_method1("find", source.clone())?;
            if !current.is_none() {
                groups.call_method1(
                    "set_exclusions",
                    (current.get_item("grp")?, policy.0, policy.1),
                )?;
            }
            Ok(())
        })?;
        app.call_method1("_listing", source)
    }

    fn manual<'py>(
        &self,
        mine: &Obj<'py>,
        other: &Obj<'py>,
        jobs: Jobs<'py>,
        limits: (usize, usize),
    ) -> PyResult<Dict<'py>> {
        mirror_begin_manual(mine, other, &jobs.0, &jobs.1, limits)?.ok_or_else(|| {
            denied(
                self.refuse.bind(mine.py()),
                409,
                "busy",
                "уже выполняется передача зеркала — дождитесь окончания",
            )
        })
    }

    fn folder<'py>(
        &self,
        target: &Dict<'py>,
        project: &Obj<'py>,
        found: &Obj<'py>,
        metadata: bool,
    ) -> PyResult<Obj<'py>> {
        self.project(target)?;
        let py = target.py();
        match mirror_destination_valid(target, project, &found.get_item("folder")?, metadata) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                if e.value(py).to_string() == "changed" {
                    Err(self.conflict(py))
                } else {
                    Err(denied(
                        self.refuse.bind(py),
                        404,
                        "not_found",
                        "найденная папка больше недоступна — обновите поиск",
                    ))
                }
            }
            result => result,
        }
    }

    fn reassign<'py>(
        &self,
        db: &Obj<'py>,
        row: &Obj<'py>,
        project: &Obj<'py>,
        found: &Dict<'py>,
        jobs: Jobs<'py>,
        callbacks: Triple<'py>,
    ) -> PyResult<()> {
        let py = db.py();
        mirror_update_folder(db, row, project, found, jobs, callbacks).map_err(|e| {
            if !e.is_instance_of::<PyValueError>(py) {
                return e;
            }
            match e.value(py).to_string().as_str() {
                "changed" => self.conflict(py),
                "busy" => self.occupied(py),
                "exists" => denied(
                    self.refuse.bind(py),
                    409,
                    "exists",
                    "эта папка уже назначена зеркалом",
                ),
                _ => e,
            }
        })
    }

    fn change_folder<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        row: &Obj<'py>,
        project: &Obj<'py>,
        found: &Dict<'py>,
        destination: (Dict<'py>, bool),
    ) -> PyResult<Dict<'py>> {
        let py = db.py();
        let app = py.import("project_mirrors")?;
        let groups = app.getattr("mirror_groups")?;
        let folder = self.folder(&destination.0, project, found, destination.1)?;
        let id = row.get_item("id")?.extract::<i64>()?;
        app.call_method1("_own_copy", (request, id))?;
        let results = app.getattr("RESULTS")?.cast_into::<PyDict>()?;
        self.transaction(db, || {
            self.reassign(
                db,
                row,
                project,
                found,
                (app.getattr("TRANSFERS")?.cast_into()?, results.clone()),
                (
                    app.getattr("_private_destination")?,
                    groups.getattr("name_key")?,
                    groups.getattr("place")?,
                ),
            )
        })?;
        mirror_forget_results(db, &results, Some(id))?;
        app.getattr("log")?
            .call_method1("info", ("зеркало: изменён адрес копии %d", id))?;
        Ok(
            obj!(py, "id"=>id, "project"=>project, "name"=>found.as_any().get_item("name")?, "folder"=>folder),
        )
    }

    fn configure<'py>(
        &self,
        db: &Obj<'py>,
        results: &Dict<'py>,
        row: &Obj<'py>,
        body: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = db.py();
        let settings = mirror_transfer_config(
            db,
            results,
            &row.get_item("id")?,
            body.getattr("auto")?.extract()?,
            body.getattr("review")?.extract()?,
        );
        match settings {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                if e.value(py).to_string() == "busy" {
                    Err(self.occupied(py))
                } else {
                    Err(denied(
                        self.refuse.bind(py),
                        422,
                        "mirror",
                        "выберите отправку или сверку после хода",
                    ))
                }
            }
            result => result,
        }
    }
}

// Манифест raw хранит состояние до приведения имён к платформе назначения.
// После слияния папок идентификатор копии определяется заново под транзакцией.
#[pyclass(get_all)]
struct MirrorComparison {
    result: Py<PyAny>,
    to: Py<PyAny>,
    raw: Py<PyAny>,
    entries: Py<PyAny>,
    current: Py<PyAny>,
    updates: Py<PyAny>,
    remove: Py<PyAny>,
    pair: Py<PyAny>,
    exclude: Py<PyAny>,
    copy: i64,
    platform: Py<PyAny>,
    source_platform: Py<PyAny>,
    revisions: Py<PyAny>,
}

#[pymethods]
impl MirrorComparison {
    #[new]
    fn new<'py>(
        scope: &Bound<'py, PyTuple>,
        trees: Pair<'py>,
        pair: &Obj<'py>,
        platforms: Pair<'py>,
        history: (bool, Dict<'py>, Obj<'py>),
        handlers: Triple<'py>,
        target: (Obj<'py>, Obj<'py>, i64),
    ) -> PyResult<Self> {
        let plan = mirror_tree_plan(scope, trees, pair, platforms.clone(), history, handlers)?;
        Ok(Self {
            result: plan.get_item(0)?.unbind(),
            to: target.0.unbind(),
            raw: plan.get_item(1)?.unbind(),
            entries: plan.get_item(2)?.unbind(),
            current: plan.get_item(3)?.unbind(),
            updates: plan.get_item(4)?.unbind(),
            remove: plan.get_item(5)?.unbind(),
            pair: pair.clone().unbind(),
            exclude: target.1.unbind(),
            copy: target.2,
            platform: platforms.0.unbind(),
            source_platform: platforms.1.unbind(),
            revisions: plan.get_item(6)?.unbind(),
        })
    }

    fn locate(&mut self, groups: &Obj<'_>, project: &Obj<'_>) -> PyResult<()> {
        if !groups.call_method1("get", (self.copy,))?.is_none() {
            self.copy = groups
                .call_method(
                    "place",
                    (self.copy,),
                    Some(&obj!(groups.py(),"project"=>project)),
                )?
                .extract()?;
        }
        Ok(())
    }
}

#[pyfunction]
fn mirror_schedule<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    scope: (i64, Obj<'py>, Obj<'py>),
    jobs: Jobs<'py>,
    limits: (usize, usize, bool),
    checks: Triple<'py>,
    handlers: Triple<'py>,
) -> PyResult<()> {
    let (aid, pid, place) = scope;
    let (transfers, results) = jobs;
    let Some((mine, pending)) = mirror_after_work(
        db,
        request,
        aid,
        &pid,
        (transfers.clone(), results),
        limits,
        checks,
    )?
    else {
        return Ok(());
    };
    let (make, loop_for, auto) = handlers;
    let py = db.py();
    let scope = request.getattr("scope")?.cast_into::<PyDict>()?.copy()?;
    let headers = PyList::empty(py);
    for header in scope.as_any().get_item("headers")?.try_iter()? {
        headers.append(header?)?;
    }
    headers.append((b"x-studio-passive".as_slice(), b"1".as_slice()))?;
    scope.set_item("headers", headers)?;
    let background = make.call1((scope,))?;
    for entry in pending.try_iter()? {
        let (other, progress): Pair<'py> = entry?.extract()?;
        let task = auto.call1((&background, &mine, &other, progress, &place))?;
        transfers.set_item(
            other.get_item("agent")?,
            loop_for.call0()?.call_method1("create_task", (task,))?,
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mirror_after_compare<'py>(
    db: &Obj<'py>,
    pair: Pair<'py>,
    comparison: &Obj<'py>,
    progress: &Dict<'py>,
    notice: Four<'py>,
    actions: Triple<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (mine, other) = pair;
    let (uid, place, agent, words) = notice;
    let (sync, notify, log) = actions;
    let py = db.py();
    let current = mirror_get_copy(db, mine.get_item("id")?.extract()?, false)?;
    let action = mirror_auto_action(&mine, &current, comparison)?;
    if action == "sync" {
        let plan = comparison.getattr("result")?.get_item("plan")?;
        return sync.call((), Some(&obj!(py,"plan"=>plan))).map(Some);
    }
    progress.set_item("state", action)?;
    if action == "differs" {
        log.call_method1(
            "info",
            (
                "зеркало %d→%d: после хода есть различия",
                mine.get_item("id")?,
                other.get_item("id")?,
            ),
        )?;
        let (body, url, tag) = mirror_reminder(words.cast()?, &place, &agent, &mine, &other)?;
        notify.call((uid, body, url, tag), Some(&obj!(py,"kind"=>"service")))?;
    }
    Ok(None)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkspaceMirrors>()?;
    m.add_class::<MirrorComparison>()?;
    m.add_function(wrap_pyfunction!(mirror_schedule, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_after_compare, m)?)?;
    Ok(())
}
