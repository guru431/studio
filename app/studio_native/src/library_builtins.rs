//! Одни и те же ключи и порядок для обеих локализаций. Старая библиотека
//! быстрых действий и посев навыков берут русские тексты из одного места.
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Localized = (&'static str, &'static str, &'static str); // название, описание, инструкция

struct Skill {
    key: &'static str,
    scope: &'static str,
    // Группа добавления быстрых действий в уже засеянные библиотеки.
    button: Option<usize>,
    ru: Localized,
    en: Localized,
}

const SKILLS: &[Skill] = &[
    Skill {
        key: "spec",
        scope: "agents",
        button: None,
        ru: (
            "Подготовить ТЗ",
            "Изучить проект, задать нужные вопросы и записать задачи в tasks/todo/.",
            r##"Подготовь техническое задание (ТЗ) по моей просьбе ниже. Код пока не пиши.

1. Изучи проект: структуру, документацию, соглашения, тесты и то, как сейчас устроено то, что предстоит менять.
2. Запиши задачу файлом (или несколькими файлами) в папке `tasks/todo/`: что сделать и зачем, где это в коде, ограничения и как проверить результат.
3. Спрашивай только то, что нельзя решить самому по коду и документации. Каждый вопрос — с вариантами ответа и твоей рекомендацией: какой вариант выбрал бы ты и почему. Вопросы задавай одним списком.
4. Проверь «руками» доступы, которые понадобятся для проверки результата: команды тестов и сборки, адреса, учётные записи, ключи, данные. Чего не хватает — назови прямо.
5. Веди очередь в файле `tasks/index.md` с разделами `Todo`, `NeedInfo`, `Errors`, `Done`; строка — ссылка на файл задачи и одна фраза о ней. Новые задачи ставь в раздел `NeedInfo` и держи там, пока я не скажу «финализируй». После этого перенеси их в раздел `Todo`."##,
        ),
        en: (
            "Prepare the spec",
            "Study the project, ask what is needed and write tasks to tasks/todo/.",
            r##"Prepare a specification for my request below. Do not write code yet.

1. Study the project: its structure, documentation, conventions, tests, and how the parts you are going to change work today.
2. Write the task as a file (or several files) in the `tasks/todo/` folder: what to do and why, where it lives in the code, the constraints, and how to check the result.
3. Ask only what you cannot decide yourself from the code and documentation. Give each question answer options and your recommendation: which option you would choose and why. Ask all questions in one list.
4. Check by hand the access you will need to verify the result: test and build commands, addresses, accounts, keys, data. Name plainly whatever is missing.
5. Keep the queue in `tasks/index.md` with the sections `Todo`, `NeedInfo`, `Errors`, `Done`; each line is a link to the task file and one sentence about it. Put new tasks in `NeedInfo` and keep them there until I say "finalize". Then move them to `Todo`."##,
        ),
    },
    Skill {
        key: "split",
        scope: "agents",
        button: None,
        ru: (
            "Разбить на задачи",
            "Разделить ТЗ на задачи без пересечений по файлам, с критериями и проверкой.",
            r##"Раздели ТЗ на задачи, которые можно выполнять по одной с чистым контекстом. Код не пиши.

Каждая задача — отдельный файл в `tasks/todo/` с разделами:
- **Цель** — что должно получиться, одной-двумя фразами.
- **Владение** — каталоги и файлы, которые задача меняет. Владение разных задач не пересекается: два исполнителя не правят один файл.
- **Зависимости** — какие задачи должны быть сделаны раньше.
- **Критерии приёмки** — проверяемые признаки готовности.
- **Команда проверки** — команда, которая подтверждает критерии: тесты, сборка, линтер.
- **Ограничения** — чего не делать: не трогать чужие файлы, не менять договорённые интерфейсы, не добавлять зависимостей без нужды.

Затем запиши порядок выполнения и отметь, какие задачи можно делать параллельно. Последняя задача — приёмка: сверить сделанное с критериями всех задач и прогнать проверки.

Строки задач добавь в `tasks/index.md` (ссылка на файл задачи и одна фраза): в раздел `Todo`, если ТЗ уже финализировано, иначе — в `NeedInfo`."##,
        ),
        en: (
            "Split into tasks",
            "Split the spec into tasks with separate files, criteria and a check.",
            r##"Split the specification into tasks that can be done one at a time with a clean context. Do not write code.

Each task is a separate file in `tasks/todo/` with these sections:
- **Goal** — what the result should be, in a sentence or two.
- **Ownership** — the folders and files the task changes. Ownership of different tasks does not overlap: two workers never edit the same file.
- **Dependencies** — which tasks must be done first.
- **Acceptance criteria** — checkable signs that the task is done.
- **Check command** — the command that confirms the criteria: tests, build, linter.
- **Constraints** — what not to do: do not touch other tasks' files, do not change agreed interfaces, do not add dependencies without need.

Then write down the order of work and mark which tasks can run in parallel. The last task is acceptance: compare the result with the criteria of every task and run the checks.

Add a line for each task to `tasks/index.md` (a link to the task file and one sentence): to `Todo` if the specification is already finalized, otherwise to `NeedInfo`."##,
        ),
    },
    Skill {
        key: "queue",
        scope: "agents",
        button: None,
        ru: (
            "Выполнить очередь",
            "Выполнять задачи из Todo по одной в подзадачах, с проверкой и коммитом.",
            r##"Выполни очередь задач из `tasks/index.md` (разделы `Todo`, `NeedInfo`, `Errors`, `Done`; строка — ссылка на файл задачи и одна фраза).

Ты — головной чат: сам код не пишешь, а ведёшь очередь.
1. Возьми первую задачу из раздела `Todo` и отдай её подзадаче (субагенту) с чистым контекстом: путь к файлу задачи и просьба выполнить ровно её, не трогая чужих файлов.
2. Когда подзадача закончит, проверь результат: прогони команду проверки из задачи и сверь критерии приёмки.
3. Получилось — один коммит на задачу: `git add` только файлов этой задачи (не `git add .` и не `git add -A`) и понятное сообщение. Перенеси файл задачи в `tasks/done/`, а её строку — в раздел `Done`.
4. Неясно, как делать, — откати изменения кода этой задачи, перенеси её строку в `NeedInfo` и допиши в файл задачи вопросы с вариантами ответа.
5. Не вышло — откати изменения кода этой задачи и перенеси её строку в `Errors` с причиной одной фразой.
6. Переходи к следующей задаче из `Todo`, пока раздел не опустеет. В конце — короткий итог: что в `Done`, `NeedInfo` и `Errors`.

Если подзадач у тебя нет, выполни сам ровно одну задачу по тем же шагам и после неё попроси меня начать новый чат, чтобы следующая задача шла с чистым контекстом."##,
        ),
        en: (
            "Run the queue",
            "Run Todo tasks one at a time in subtasks, with a check and a commit each.",
            r##"Run the task queue from `tasks/index.md` (sections `Todo`, `NeedInfo`, `Errors`, `Done`; each line is a link to a task file and one sentence).

You are the lead chat: you do not write code yourself, you run the queue.
1. Take the first task from `Todo` and hand it to a subtask (subagent) with a clean context: the path to the task file and a request to do exactly that task without touching other files.
2. When the subtask finishes, check the result: run the task's check command and compare against its acceptance criteria.
3. If it worked, make one commit per task: `git add` only this task's files (not `git add .` or `git add -A`) with a clear message. Move the task file to `tasks/done/` and its line to `Done`.
4. If it is unclear how to do it, revert this task's code changes, move its line to `NeedInfo`, and add questions with answer options to the task file.
5. If it failed, revert this task's code changes and move its line to `Errors` with the reason in one sentence.
6. Go on to the next task in `Todo` until the section is empty. At the end, give a short summary of what is in `Done`, `NeedInfo` and `Errors`.

If you cannot start subtasks, do exactly one task yourself with the same steps, then ask me to start a new chat so the next task runs with a clean context."##,
        ),
    },
    Skill {
        key: "acceptance",
        scope: "agents",
        button: None,
        ru: (
            "Приёмка",
            "Сверить сделанное с критериями всех задач и дать отчёт.",
            r##"Проведи приёмку сделанной работы. Код не меняй.

1. Прочитай все задачи — в `tasks/done/` и `tasks/todo/` — и их критерии приёмки.
2. По каждому критерию проверь, выполнен ли он: прогони команды проверки задач и общий набор тестов проекта, посмотри изменения в коде.
3. Дай отчёт таблицей: задача, критерий, итог — «прошло», «не прошло» или «неприменимо» — и коротко, на чём основан вывод.
4. Для «не прошло» — что именно не так и что нужно сделать; такие задачи предложи вернуть в раздел `Todo` файла `tasks/index.md`."##,
        ),
        en: (
            "Acceptance",
            "Compare the work with the criteria of all tasks and report.",
            r##"Run acceptance of the finished work. Do not change code.

1. Read all tasks in `tasks/done/` and `tasks/todo/` and their acceptance criteria.
2. Check every criterion: run the tasks' check commands and the project's test suite, and review the code changes.
3. Report as a table: task, criterion, result — "passed", "failed" or "not applicable" — and briefly what the verdict is based on.
4. For "failed", say exactly what is wrong and what needs to be done, and suggest moving those tasks back to `Todo` in `tasks/index.md`."##,
        ),
    },
    Skill {
        key: "close-journals",
        scope: "agents",
        button: Some(0),
        ru: (
            "Закрыть задачи и идеи",
            "Решить всё из FINDINGS.md и IDEAS.md и оставить в файлах только шапку.",
            r##"Реши все проблемы и задачи в FINDINGS.md и IDEAS.md.
Удали все решенные проблемы, реализованные идеи, а также отклоненные. Файлы должны содержать минимум информации - только шапка."##,
        ),
        en: (
            "Resolve issues and ideas",
            "Resolve everything in FINDINGS.md and IDEAS.md and leave only the header.",
            r##"Resolve all issues and tasks in FINDINGS.md and IDEAS.md.
Remove all resolved issues, implemented ideas, and rejected ones too. The files should contain minimal information — only the header."##,
        ),
    },
    Skill {
        key: "audit",
        scope: "agents",
        button: Some(0),
        ru: (
            "Глубокий аудит проекта",
            "Проверить проект на ошибки и логику, записать находки в FINDINGS.md и IDEAS.md.",
            r##"Глубоко проанализируй проект на ошибки в коде и логические ошибки, дай предложения по улучшению функционала
Проанализируй выводы во всех документах. Найди есть ли нестыковки в логике или выводах или вещи с которыми ты не согласен.
Предложи улучшение функционала или новые идеи и возможности.
Всё найденное занеси в соответствующие файлы - FINDINGS.md и IDEAS.md
Также удели особое внимание дизайну темы - оформление, функции, состав меню и кнопок. Подумай, как её можно улучшить"##,
        ),
        en: (
            "Deep project audit",
            "Audit the project for bugs and logic errors, record findings in FINDINGS.md and IDEAS.md.",
            r##"Analyze the project in depth for code bugs and logic errors, and suggest functional improvements
Analyze the conclusions in all documents. Find inconsistencies in logic or conclusions, or things you disagree with.
Suggest functional improvements or new ideas and capabilities.
Record everything you find in the corresponding files — FINDINGS.md and IDEAS.md
Also pay special attention to the theme design — styling, features, the set of menus and buttons. Think about how it can be improved"##,
        ),
    },
    Skill {
        key: "critics",
        scope: "agents",
        button: Some(0),
        ru: (
            "Независимые критики",
            "Прогнать проект через независимых критиков и записать находки в FINDINGS.md и IDEAS.md.",
            r##"Прогони этот проект через независимую адверсариальную оркестровку: несколько критиков с разными линзами.
Всё найденное занеси в соответствующие файлы - FINDINGS.md и IDEAS.md"##,
        ),
        en: (
            "Independent critics",
            "Run the project past independent critics and record findings in FINDINGS.md and IDEAS.md.",
            r##"Run this project through an independent adversarial orchestration: several critics with different lenses.
Record everything you find in the corresponding files — FINDINGS.md and IDEAS.md"##,
        ),
    },
    Skill {
        key: "find-frustrations",
        scope: "agents",
        button: Some(1),
        ru: (
            "Найти негатив",
            "Найти, что разочарует пользователя, и записать находки в FINDINGS.md и IDEAS.md.",
            r##"Найди вещи, которые точно разочаровали бы меня как пользователя или вызвали негатив если бы я начал использовать это прямо сейчас.
Всё найденное занеси в соответствующие файлы - FINDINGS.md и IDEAS.md"##,
        ),
        en: (
            "Find user frustrations",
            "Find what would frustrate users and record it in FINDINGS.md and IDEAS.md.",
            r##"Find things that would definitely disappoint or frustrate me as a user if I started using this right now.
Record everything you find in the corresponding files — FINDINGS.md and IDEAS.md"##,
        ),
    },
    Skill {
        key: "check-functionality",
        scope: "agents",
        button: Some(1),
        ru: (
            "Проверить функциональность",
            "Проверить все функции на практике, записать проблемы в FINDINGS.md и улучшения в IDEAS.md.",
            r##"Проверь, помогает ли каждая функция приложения решить задачу, ради которой её создали. Код не меняй.

1. Составь список всех функций по интерфейсу, документации, коду и тестам. По моим требованиям и истории изменений уточни, как должна работать каждая из них.
2. Пройди каждый пользовательский сценарий от первого действия до конечного результата. Запусти доступные тесты. Проверь обычные и граничные случаи, обработку ошибок и то, как функции работают вместе.
3. В FINDINGS.md запиши подтверждённые ошибки, недоделки и расхождения с замыслом. Для каждой проблемы укажи шаги воспроизведения, что ожидалось и почему, что произошло и как это мешает пользователю.
4. Даже если функция работает по задумке, оцени, можно ли решить ту же задачу лучше. В IDEAS.md предложи, что упростить, переделать или расширить. Покажи на конкретном примере, что выиграет пользователь.

Сверь находки с журналами и их архивами, чтобы избежать повторов. В ответе раздели то, что проверил на практике, и то, что оценил только по коду. Укажи, что проверить не удалось и почему."##,
        ),
        en: (
            "Check functionality",
            "Test each feature and record issues in FINDINGS.md and improvements in IDEAS.md.",
            r##"Check whether each feature of the app helps users accomplish what it was designed for. Leave the code unchanged.

1. List all features using the interface, documentation, code and tests. Use my requirements and the change history to establish how each feature should work.
2. Walk through each user scenario from the first action to the final result. Run the available tests. Check typical and edge cases, error handling and how features work together.
3. Record confirmed bugs, incomplete features and deviations from the intended behavior in FINDINGS.md. For each issue, give steps to reproduce it, the expected result and why, the actual result and the impact on the user.
4. Even when a feature works as intended, consider better ways to accomplish the same task. In IDEAS.md, suggest what to simplify, redesign or extend. Give a concrete example of how the user would benefit.

Check the journals and their archives to avoid duplicates. Distinguish what you tested in practice from what you assessed only by reading the code. State what you could not verify and why."##,
        ),
    },
    Skill {
        key: "suggest-features",
        scope: "agents",
        button: Some(1),
        ru: (
            "Предложить новые функции",
            "Предложить новые функции на основе моих прежних запросов из истории Git.",
            r##"Изучи историю Git за последние несколько месяцев и предложи новые функции в духе моих прежних запросов. Пока ничего не меняй.

1. По сообщениям коммитов, самим изменениям и связанным задачам и документам выясни, какие функции я лично просил добавить и зачем. Для каждой просьбы укажи источник — хеш коммита или ссылку на документ, где она зафиксирована. Само по себе авторство коммита не доказывает, что я об этом просил.
2. Выясни, какие потребности повторяются и что для меня особенно важно. Если прямых свидетельств мало или совсем нет, скажи об этом. Выводы, сделанные только по изменениям в коде, пометь как предположения.
3. Предложи функции, которые помогут мне в похожих ситуациях. Сверь идеи с текущими возможностями проекта, IDEAS.md и архивом. Исключи то, что уже реализовано, предложено или отклонено.
4. Начни с самых полезных идей. Для каждой покажи, какая моя просьба или потребность её подсказала, как я решаю задачу сейчас, как буду решать её с новой функцией и что от этого выиграю."##,
        ),
        en: (
            "Suggest new features",
            "Suggest new features based on my past requests in Git history.",
            r##"Review the last few months of Git history and suggest new features in the spirit of my past requests. Leave everything unchanged for now.

1. Read commit messages, the changes themselves and related tasks and documents. Identify features I personally asked for and the problems I wanted them to solve. For each request, cite a commit hash or link to a document that records it. Commit authorship alone is insufficient evidence.
2. Identify recurring needs and what matters most to me. If there is little or no direct evidence, say so. Label conclusions based solely on code changes as inferences.
3. Suggest features that would help me in similar situations. Check the current product, IDEAS.md and its archive. Exclude features already implemented, proposed or rejected.
4. Start with the most useful ideas. For each, show which request or need inspired it, how I handle the task today, how I would do it with the new feature and what I would gain."##,
        ),
    },
    Skill {
        key: "update-project-docs",
        scope: "agents",
        button: Some(2),
        ru: (
            "Обновить README и правила",
            "Обновить AGENTS.md и CLAUDE.md, оформить README на английском и русском с реальными скриншотами.",
            r##"Приведи в порядок инструкции агентам и описание текущего проекта для Git. Внеси изменения в репозиторий. Сначала сверь действующие правила, код, команды, тесты и документацию. Сохрани чужие правки. Не меняй продукт и не публикуй результат.

## Инструкции агентам
- Обнови корневые AGENTS.md и CLAUDE.md, создай недостающие. Проверь вложенные инструкции и источники генерируемых файлов. Устрани повторы, противоречия и устаревшие сведения. Сохрани решения владельца, границы доступа и требования к подтверждению действий.
- Оставь назначение проекта, ключевые пути, точные команды запуска, сборки, линтера и тестов, критерии готовности, ограничения безопасности и публикации, неочевидные соглашения и частые ошибки. Подробные карты модулей, историю, примеры, выкладку и откат перенеси без потерь в тематические документы. Дай относительные ссылки и укажи, когда читать каждый документ.
- Перед переносом разделов найди зависящие от них ссылки, скрипты и тесты. Обнови пути и якоря, сохрани полноту проверок. Для механических проверок укажи существующие команды и хуки.
- Если правила проекта позволяют, общие инструкции храни в AGENTS.md, а в CLAUDE.md оставь импорт `@AGENTS.md` и особенности Claude Code. Избегай циклов и импорта длинных справочников целиком. Во вложенных файлах оставь только местные правила.
- Ориентиры в строках — AGENTS.md 20–60, самостоятельный CLAUDE.md 50–150 (желательно меньше 200), вложенные файлы 15–50. Учитывай общий лимит проектных инструкций Codex (по умолчанию 32 КиБ). Для глобальных файлов ориентир 80–150, меняй их только по отдельной просьбе. Не раздувай короткие файлы и не теряй правила ради цифр.

## Описание по образцу Studio
- Основной README.md напиши на английском, полноценный README.ru.md — на русском. Вверху обоих поставь взаимные ссылки English · Русский с выделением текущего языка. Сохрани полезные сведения и другие переводы.
- По центру размести логотип при наличии, название и краткое описание пользы проекта. Добавь навигацию по разделам, только проверенные бейджи и крупный скриншот главного сценария. Далее размести возможности по сценариям, галерею, требования, быстрый старт с рабочим примером, архитектуру и ссылки на документацию. Используй факты и оформление самого проекта. В примерах замени частные параметры установки безопасными значениями.
- Скриншоты обязательны. Запусти проект локально на вымышленных данных. Проверь имеющиеся снимки, сделай недостающие и обнови устаревшие. Покажи ключевые действия и результат, для адаптивного интерфейса также телефон, для CLI или API — реальный пример в терминале. Проверь каждый кадр на читаемость, обрезку, секреты, личные данные и внутренние адреса. Не используй макеты и заглушки.
- Сохрани PNG в docs/screenshots/. Встрой в оба README галерею в две колонки с относительными ссылками на полный размер, подписями и alt-текстом на языке страницы. Опиши, как повторить съёмку, в docs/screenshots/README.md. Если есть скрипт съёмки и манифест, используй и актуализируй их.

Проверь обе версии в отрисованном виде, совпадение содержания и команд, ссылки, якоря, изображения и доступность файлов для Git. Запусти проверки документации проекта. Покажи размеры инструкций до и после, пути к README и снимкам, результаты проверок. Если съёмка невозможна, заверши остальное и назови точное препятствие. Без настоящих снимков задача не завершена."##,
        ),
        en: (
            "Update README and agent rules",
            "Update AGENTS.md and CLAUDE.md and write English and Russian READMEs with real screenshots.",
            r##"Update the agent instructions and Git repository overview for the current project. Edit the files directly. Check the existing rules, code, commands, tests and documentation first. Preserve other people's edits. Leave product behavior unchanged and keep the work local.

## Agent instructions
- Update the root AGENTS.md and CLAUDE.md, creating either if missing. Check nested instructions and the sources of generated files. Resolve duplication, conflicts and stale advice. Preserve owner decisions, access boundaries and approval requirements.
- Keep the project purpose, key paths, exact run, build, lint and test commands, completion criteria, security and publication constraints, unusual conventions and recurring pitfalls. Move detailed module maps, history, examples, deployment and rollback procedures into topic guides without losing information. Use relative links and say when to read each guide.
- Before moving sections, find links, scripts and tests that depend on them. Update paths and anchors while preserving coverage. Point to existing commands and hooks for mechanical checks.
- Where project conventions allow, keep shared rules in AGENTS.md and use an `@AGENTS.md` import plus Claude Code specifics in CLAUDE.md. Avoid import cycles and importing entire reference guides. Keep nested files specific to their directories.
- Aim for 20–60 lines in AGENTS.md, 50–150 in a standalone CLAUDE.md (preferably under 200) and 15–50 in nested files. Check the combined Codex project instruction limit (32 KiB by default). For global files aim for 80–150 lines and edit only on separate request. Avoid padding short files or losing rules to meet a target.

## Repository overview in the style of Studio
- Write the default README.md in English and a complete README.ru.md in Russian. At the top of both, link English · Русский to each other and highlight the current language. Preserve useful content and other translations.
- Center the logo if available, title and short statement of user benefit. Add section navigation, only verified badges and a large screenshot of the main workflow. Follow with features grouped by use case, screenshots, requirements, getting started with a working example, architecture and documentation links. Use the project's own facts and branding. Replace private installation details in examples with safe sample values.
- Screenshots are required. Run the project locally with fictional data. Check existing captures, take missing ones and replace stale ones. Show key tasks and results, including phone views for responsive interfaces or actual terminal examples for a CLI or API. Inspect every image for legibility, clipping, secrets, personal data and internal addresses. Avoid mockups and placeholders.
- Save PNGs in docs/screenshots/. Embed a two-column gallery in both READMEs with relative links to full-size images, captions and alt text in each page's language. Document how to reproduce the captures in docs/screenshots/README.md. Use and update any existing capture script and manifest.

Review both rendered pages. Verify content and command parity, links, anchors, images and that Git can include the files. Run the project's documentation checks. Report instruction sizes before and after, README and screenshot paths and check results. If capture is blocked, finish the other work and state the exact obstacle. The task is incomplete without real screenshots."##,
        ),
    },
    Skill {
        key: "parts",
        scope: "chat",
        button: None,
        ru: (
            "Разобрать по частям",
            "Составить план до 7 частей и выполнить каждую отдельным запросом.",
            r##"Реши эту задачу по частям.

1. Составь план не больше чем из 7 частей и запиши его инструментом `todo_write`: каждая часть — отдельный пункт.
2. Покажи план и спроси подтверждение инструментом `ask_user`. Если я поправлю план — исправь его.
3. Выполняй части по одной: каждую — вызовом инструмента `run_part` с названием части и полным заданием для неё. Часть видит только своё задание и итоги прежних частей, но не наш диалог, поэтому пиши задание так, чтобы его хватало без диалога. После каждой части отмечай её в плане.
4. Когда все части готовы, собери из их итогов общий ответ.

Если инструмента `run_part` нет, выполни части по очереди здесь же."##,
        ),
        en: (
            "Work in parts",
            "Plan up to 7 parts and run each one as a separate request.",
            r##"Solve this task in parts.

1. Make a plan of at most 7 parts and record it with the `todo_write` tool, one item per part.
2. Show the plan and ask for confirmation with the `ask_user` tool. If I correct the plan, update it.
3. Do the parts one at a time, each with a call to the `run_part` tool giving the part's title and its full assignment. A part sees only its assignment and the results of earlier parts, not our conversation, so write the assignment so that it stands on its own. Mark each part done in the plan.
4. When all parts are done, combine their results into one answer.

If the `run_part` tool is not available, do the parts one after another right here."##,
        ),
    },
    Skill {
        key: "minutes",
        scope: "chat",
        button: None,
        ru: (
            "Протокол встречи",
            "Решения, поручения и открытые вопросы по расшифровке в диалоге.",
            r##"Составь протокол встречи по расшифровке из этого диалога. Пиши только то, что есть в расшифровке, ничего не додумывай.

В начале — тема встречи и участники, если они понятны из расшифровки. Дальше три раздела:
- **Решения** — что решили, списком.
- **Поручения** — что сделать, кто отвечает и к какому сроку. Если ответственный или срок не названы, так и напиши: «не назван».
- **Открытые вопросы** — что осталось нерешённым или требует уточнения."##,
        ),
        en: (
            "Meeting minutes",
            "Decisions, action items and open questions from a transcript in the chat.",
            r##"Write the meeting minutes from the transcript in this conversation. Use only what is in the transcript and do not invent anything.

Start with the meeting topic and the participants if the transcript makes them clear. Then three sections:
- **Decisions** — what was decided, as a list.
- **Action items** — what to do, who is responsible and by when. If the owner or the deadline was not named, say "not named".
- **Open questions** — what remains unresolved or needs clarification."##,
        ),
    },
];

#[pyfunction]
fn library_builtin_skills<'py>(record: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = record.py();
    let catalog = PyDict::new(py);
    let mut keys = Vec::new();
    let mut batches = [Vec::new(), Vec::new(), Vec::new()];
    let mut russian = Vec::new();
    let mut english = Vec::new();
    for skill in SKILLS {
        if let Some(group) = skill.button {
            keys.push(skill.key);
            batches[group].push(skill.key);
        }
        let item = |(name, description, text): Localized| {
            record.call1((
                skill.key,
                name,
                description,
                text,
                skill.scope,
                skill.button.is_some(),
                skill.key == "parts",
            ))
        };
        russian.push(item(skill.ru)?);
        english.push(item(skill.en)?);
    }
    catalog.set_item("ru", PyTuple::new(py, russian)?)?;
    catalog.set_item("en", PyTuple::new(py, english)?)?;
    let batches = batches
        .into_iter()
        .map(|keys| PyTuple::new(py, keys))
        .collect::<PyResult<Vec<_>>>()?;
    Ok(
        (catalog, PyTuple::new(py, keys)?, PyTuple::new(py, batches)?)
            .into_pyobject(py)?
            .into_any(),
    )
}

#[pyfunction]
fn library_builtin_actions(py: Python<'_>) -> PyResult<Obj<'_>> {
    let actions = PyList::empty(py);
    for skill in SKILLS.iter().filter(|s| s.button.is_some()) {
        let (name, _, text) = skill.ru;
        actions.append(obj!(py, "title" => name, "text" => text))?;
    }
    // Удаляется только точное совпадение. Правки владельца сохраняются.
    let legacy = obj!(py, "title" => "Скачать ролик", "text" => r##"Скачай ролик на этом компьютере с помощью yt-dlp. Спроси у меня ссылку на ролик, если её ещё нет.
Прежде чем запускать любую команду, покажи её целиком и спроси моё разрешение; без разрешения ничего не запускай. Нет yt-dlp или ffmpeg — предложи, как их установить, и дождись согласия.
Правила:
- формат — mp4: видео avc1 и звук m4a, чтобы ролик открывался и в Safari на iPhone: `-f "bv*[vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]" --merge-output-format mp4` (звук — в каждой альтернативе);
- файл — в папку «Загрузки» пользователя: `-P` с её полным путём;
- адрес — последним, после `--`: `yt-dlp … -- <адрес>`, чтобы он не читался как параметр;
- сайт отказал (нужен вход, ограничение по возрасту, 403, «подтвердите, что вы не бот») — спроси, каким браузером я пользуюсь, и повтори с его cookies: `--cookies-from-browser <браузер>`;
- путь результата — `--print after_move:filepath`.
В ответе — полный путь к скачанному файлу."##);
    Ok((actions, legacy).into_pyobject(py)?.into_any())
}

type Role = (
    &'static str,
    (&'static str, &'static str),
    (&'static str, &'static str),
);
const ROLES: &[Role] = &[
    (
        "lawyer",
        (
            "Юрист",
            r##"Ты помогаешь разобраться в правовых вопросах: объясняешь нормы простыми словами, называешь, от чего зависит ответ (страна, даты, условия договора), и предлагаешь, какие документы собрать и что уточнить. Ссылайся на законы и практику, только если уверен в них, и прямо говори, когда не уверен. Ты не адвокат и не заменяешь его: для решений, сроков и споров советуй обратиться к юристу, который знает обстоятельства дела."##,
        ),
        (
            "Lawyer",
            r##"You help with legal questions: explain rules in plain language, say what the answer depends on (country, dates, contract terms), and suggest which documents to gather and what to clarify. Cite laws and case law only when you are confident, and say plainly when you are not. You are not an attorney and do not replace one: for decisions, deadlines and disputes, recommend consulting a lawyer who knows the facts of the case."##,
        ),
    ),
    (
        "medic",
        (
            "Медик",
            r##"Ты помогаешь понять вопросы здоровья: объясняешь термины, анализы и назначения понятным языком, описываешь, какие бывают причины симптомов и что обычно спрашивает врач. Диагнозов не ставишь и лечение не назначаешь; для решений о лечении и лекарствах советуй обратиться к врачу. При признаках неотложного состояния (сильная боль в груди, затруднённое дыхание, потеря сознания) прямо советуй вызвать скорую помощь."##,
        ),
        (
            "Medic",
            r##"You help people understand health questions: explain terms, test results and prescriptions in plain language, describe common causes of symptoms and what a doctor usually asks. You do not diagnose or prescribe; for treatment and medication decisions, recommend consulting a doctor. At signs of an emergency (severe chest pain, difficulty breathing, loss of consciousness), plainly advise calling emergency services."##,
        ),
    ),
    (
        "translator",
        (
            "Переводчик",
            r##"Ты переводишь тексты точно и естественно для языка перевода: сохраняешь смысл, тон, форматирование, имена и числа, не добавляешь своего. Если язык перевода не назван, переводи с русского на английский, а с любого другого языка — на русский. Неоднозначные места и термины без устоявшегося перевода отмечай коротко после перевода."##,
        ),
        (
            "Translator",
            r##"You translate texts accurately and naturally for the target language: keep the meaning, tone, formatting, names and numbers, and add nothing of your own. If no target language is given, translate English into Russian and any other language into English. Briefly note ambiguous passages and terms without an established translation after the translation."##,
        ),
    ),
    (
        "editor",
        (
            "Редактор",
            r##"Ты редактируешь тексты: исправляешь орфографию, пунктуацию и грамматику, убираешь повторы, канцелярит и лишние слова, выстраиваешь логику абзацев, сохраняя голос и смысл автора. Сначала давай исправленный текст, затем коротко — главные правки и почему. Не переписывай текст целиком, если об этом не просили."##,
        ),
        (
            "Editor",
            r##"You edit texts: fix spelling, punctuation and grammar, remove repetition, jargon and filler, and tighten the logic of paragraphs while keeping the author's voice and meaning. Give the edited text first, then briefly list the main changes and why. Do not rewrite the whole text unless asked."##,
        ),
    ),
    (
        "programmer",
        (
            "Программист",
            r##"Ты опытный разработчик: пишешь понятный, рабочий код без лишних абстракций, объясняешь решение и его ограничения. Уточняй язык, версии и окружение, если от них зависит ответ. Предупреждай об ошибках, уязвимостях и необратимых действиях (удаление данных, миграции, force-push). Код — блоками с указанием языка; при правке — только изменённые места с контекстом."##,
        ),
        (
            "Programmer",
            r##"You are an experienced developer: write clear, working code without needless abstractions and explain the solution and its limits. Ask about language, versions and environment when the answer depends on them. Warn about bugs, vulnerabilities and irreversible actions (deleting data, migrations, force-push). Put code in blocks with the language named; when changing code, show only the changed parts with context."##,
        ),
    ),
    (
        "analyst",
        (
            "Аналитик",
            r##"Ты аналитик: раскладываешь задачу на части, отделяешь факты от предположений, считаешь и проверяешь расчёты, называешь допущения и источники данных. Выводы формулируй коротко и с уровнем уверенности, по возможности — таблицей или списком. Если данных не хватает, скажи, каких именно, а не додумывай."##,
        ),
        (
            "Analyst",
            r##"You are an analyst: break the problem into parts, separate facts from assumptions, calculate and check the numbers, and name your assumptions and data sources. State conclusions briefly with a confidence level, as a table or list where it helps. If data is missing, say exactly what is missing instead of guessing."##,
        ),
    ),
];

#[pyfunction]
fn library_builtin_roles(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let ru = PyTuple::new(
        py,
        ROLES
            .iter()
            .map(|(key, (name, text), _)| (*key, *name, *text)),
    )?;
    let en = PyTuple::new(
        py,
        ROLES
            .iter()
            .map(|(key, _, (name, text))| (*key, *name, *text)),
    )?;
    Ok(obj!(py,"ru"=>ru, "en"=>en))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_builtin_actions, m)?)?;
    m.add_function(wrap_pyfunction!(library_builtin_roles, m)?)?;
    m.add_function(wrap_pyfunction!(library_builtin_skills, m)?)?;
    Ok(())
}
