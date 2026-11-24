// Куда диктуем: приложение в фокусе на нажатии шортката. Уходит в чистку текста
// (/api/dictation/cleanup, поле app): в терминале команды остаются командами, в мессенджере —
// разговорный тон. Читает platform::foreground_app() (exe + заголовок окна), здесь — только
// перевод в человеческое имя. Заголовок окна берём лишь у браузеров: там имя exe ничего не
// говорит («Chrome»), а заголовок вкладки — да («Gmail», «Claude»).

const NAMES: &[(&str, &str)] = &[
    ("code", "Visual Studio Code"),
    ("cursor", "Cursor"),
    ("windowsterminal", "Windows Terminal"),
    ("powershell", "PowerShell"),
    ("pwsh", "PowerShell"),
    ("cmd", "Command Prompt"),
    ("telegram", "Telegram"),
    ("slack", "Slack"),
    ("discord", "Discord"),
    ("whatsapp", "WhatsApp"),
    ("teams", "Microsoft Teams"),
    ("ms-teams", "Microsoft Teams"),
    ("outlook", "Outlook"),
    ("olk", "Outlook"),
    ("winword", "Microsoft Word"),
    ("excel", "Microsoft Excel"),
    ("powerpnt", "PowerPoint"),
    ("notion", "Notion"),
    ("obsidian", "Obsidian"),
    ("notepad", "Notepad"),
    ("claude", "Claude"),
    ("chatgpt", "ChatGPT"),
    ("figma", "Figma"),
    ("linear", "Linear"),
];

const BROWSERS: &[(&str, &str)] = &[
    ("chrome", "Google Chrome"),
    ("msedge", "Microsoft Edge"),
    ("firefox", "Firefox"),
    ("brave", "Brave"),
    ("opera", "Opera"),
    ("arc", "Arc"),
    ("vivaldi", "Vivaldi"),
];

/// exe без пути и расширения + заголовок окна → «Slack», «Google Chrome — Gmail».
pub fn describe(exe: &str, title: &str) -> Option<String> {
    let stem = exe.rsplit(['\\', '/']).next().unwrap_or(exe);
    let stem = stem.strip_suffix(".exe").or_else(|| stem.strip_suffix(".EXE")).unwrap_or(stem);
    let key = stem.to_lowercase();
    if key.is_empty() || key == "skriptly" || key == "explorer" {
        return None;
    }
    if let Some((_, name)) = BROWSERS.iter().find(|(k, _)| *k == key) {
        // «Gmail - Inbox - Google Chrome» → «Gmail - Inbox»: хвост с именем браузера не нужен
        let page = title.rsplit_once(" - ").map(|(p, _)| p).unwrap_or(title).trim();
        let page: String = page.chars().take(60).collect();
        return Some(if page.is_empty() { name.to_string() } else { format!("{name} — {page}") });
    }
    if let Some((_, name)) = NAMES.iter().find(|(k, _)| *k == key) {
        return Some(name.to_string());
    }
    Some(stem.chars().take(40).collect())
}

/// Приложение в фокусе сейчас (None — не удалось узнать или это сам Skriptly).
pub fn current() -> Option<String> {
    let (exe, title) = crate::platform::foreground_app()?;
    describe(&exe, &title)
}

#[cfg(test)]
mod tests {
    use super::describe;

    #[test]
    fn known_apps_get_friendly_names() {
        assert_eq!(describe(r"C:\Users\x\AppData\Local\Programs\Microsoft VS Code\Code.exe", "main.rs").as_deref(),
                   Some("Visual Studio Code"));
        assert_eq!(describe("Telegram.exe", "Mykyta").as_deref(), Some("Telegram"));
    }

    #[test]
    fn browsers_use_the_page_title() {
        assert_eq!(describe("chrome.exe", "Inbox (3) - Gmail - Google Chrome").as_deref(),
                   Some("Google Chrome — Inbox (3) - Gmail"));
        assert_eq!(describe("msedge.exe", "").as_deref(), Some("Microsoft Edge"));
    }

    #[test]
    fn own_window_and_desktop_are_skipped() {
        assert_eq!(describe("skriptly.exe", "Skriptly"), None);
        assert_eq!(describe("explorer.exe", ""), None);
        assert_eq!(describe("SomeTool.exe", "x").as_deref(), Some("SomeTool"));
    }
}
