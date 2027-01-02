// The settings page. A part of Main.qml on its own: Qt takes far longer to compile one large file than several small ones.
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Shapes

Item {
    property alias lanAccess: lanAccess
    property alias settingsScroll: settingsScroll
    // The settings page, right of the side bar in the page column.
    objectName: "settingsDialog"; visible: win.pane === "settings"
    anchors.left: sidebar.right; anchors.right: parent.right; anchors.top: parent.top; anchors.bottom: parent.bottom
    anchors.topMargin: header.height
    // Leaving Settings leaves its sets of choices: a keyboard choice still waiting is picked first, as leaving with Tab.
    onVisibleChanged: if (!visible) { proxyModeChoice.flush(); sourceChoiceGroup.flush() }
    ColumnLayout {
        // One scroll bar width wider on the right: the cards keep the page column, the bar sits just outside it.
        x: (parent.width - win.paneColumn) / 2; width: win.paneColumn + settingsScroll.ScrollBar.vertical.width; height: parent.height; spacing: 20
        Item { Layout.preferredHeight: 16 }
        FText { objectName: "settingsHeading"; Layout.rightMargin: settingsScroll.ScrollBar.vertical.width; text: t("Settings", "设置"); horizontalAlignment: Text.AlignHCenter; Layout.fillWidth: true
                font.pixelSize: win.compact ? 26 : theme.hero; font.weight: Font.DemiBold }
        Item {
            // Page tabs as the toolbar of a macOS settings window: icon over name, the current one on a light ground.
            objectName: "settingsTabs"; Layout.fillWidth: true; Layout.rightMargin: settingsScroll.ScrollBar.vertical.width
            implicitHeight: 45      // 8 px between the current tab's ground and the line
            Row {
                id: settingsTabRow
                // Side space of a name: less where the three would reach past the column (French in the narrowest window).
                readonly property int side: {
                    var all = 2 * spacing
                    for (var i = 0; i < settingsTabRepeater.count; i++) { var one = settingsTabRepeater.itemAt(i); all += one ? Math.max(76, one.nameWidth + 28) : 76 }
                    return all > parent.width ? 7 : 14
                }
                // Pulled up under the heading so the cards start near where A starts and the last card stays whole.
                anchors.horizontalCenter: parent.horizontalCenter; y: -12; spacing: 6
                Repeater {
                    id: settingsTabRepeater
                    model: [{value: "downloads", label: t("Downloads", "下载"), icon: "download"},
                            {value: "general", label: t("Preferences", "偏好"), icon: "settings"},
                            {value: "advanced", label: t("Environment", "环境"), icon: "decoder"}]
                    delegate: AbstractButton {
                        id: tab
                        required property var modelData
                        objectName: "settingsTabs-" + modelData.value
                        readonly property bool current: settingsTab === modelData.value
                        readonly property real nameWidth: tabName.implicitWidth
                        width: Math.max(76, nameWidth + 2 * settingsTabRow.side); height: 48
                        hoverEnabled: true; focusPolicy: Qt.StrongFocus; activeFocusOnTab: current
                        // One tab stop; Left/Right/Home/End move between the tabs and wrap at the ends.
                        Keys.onPressed: function(event) {
                            var i = settingsTabRepeater.model.findIndex(function(m) { return m.value === modelData.value }), n = -1
                            if (event.key === Qt.Key_Right) n = (i + 1) % 3
                            else if (event.key === Qt.Key_Left) n = (i + 2) % 3
                            else if (event.key === Qt.Key_Home) n = 0
                            else if (event.key === Qt.Key_End) n = 2
                            if (n < 0) return
                            settingsTab = settingsTabRepeater.model[n].value; settingsTabRepeater.itemAt(n).forceActiveFocus(); event.accepted = true
                        }
                        text: modelData.label; Accessible.role: Accessible.PageTab; Accessible.name: text
                        onClicked: settingsTab = modelData.value
                        background: Rectangle {
                            radius: theme.radiusMd
                            color: tab.current ? Qt.alpha(theme.text, theme.lite ? 0.07 : 0.09) : tab.hovered ? Qt.alpha(theme.text, 0.04) : "transparent"
                            border.width: tab.visualFocus ? 2 : 0; border.color: theme.accentHover
                        }
                        contentItem: Item {
                            FIcon { anchors.horizontalCenter: parent.horizontalCenter; y: 6; width: 20; height: 20; kind: tab.modelData.icon; weight: 1.7
                                    ink: tab.current ? theme.accent : theme.muted }
                            FText { id: tabName; anchors.horizontalCenter: parent.horizontalCenter; y: 26; text: tab.text
                                    font.pixelSize: theme.micro; font.weight: tab.current ? Font.DemiBold : Font.Medium
                                    color: tab.current ? theme.text : theme.muted }
                        }
                    }
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: theme.border }
        }
        ScrollView {
            ScrollBar.vertical: FScrollBar {}
            ScrollBar.horizontal: FScrollBar { policy: ScrollBar.AlwaysOff }
            id: settingsScroll
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.bottomMargin: 8; contentWidth: availableWidth; clip: true
            // The list never scrolls sideways; its hidden bar would take the clicks along the bottom edge.
            ColumnLayout {
                width: settingsScroll.availableWidth - settingsScroll.ScrollBar.vertical.width; spacing: 24
                // Not while an update is only looked for: its own key says that, and a line here would move the page.
                FText { objectName: "settingsActionNotice"; visible: !!s.action_notice && s.action_notice !== s.update.check_text && !s.version_refused && s.action_notice !== s.busy_reason; text: s.action_notice || ""; color: theme.muted; Layout.fillWidth: true }
                FText { objectName: "settingsBusyReason"; visible: s.busy_reason !== s.update.check_text && (!s.can_manage || !s.can_cleanup) && (!s.action_notice || s.action_notice === s.busy_reason); text: s.busy_reason; color: theme.muted; Layout.fillWidth: true }
                ColumnLayout {
                    Layout.fillWidth: true; visible: settingsTab === "downloads"; spacing: 24
                    FGroup {
                        Layout.fillWidth: true; title: t("Download source", "下载源")
                        FSegmented {
                            id: sourceChoiceGroup; objectName: "sourceChoice"; settle: 500; Layout.fillWidth: true; current: s.source; onPicked: function(value) { backend.selectSource(value) }
                            options: [{value: "auto", label: t("Automatic", "自动选择")}, {value: "official", label: "Hugging Face"}, {value: "hf-mirror", label: t("HF Mirror", "HF 镜像")}, {value: "modelscope", label: t("ModelScope", "魔搭")}]
                        }
                        FText { text: t("Downloads continue from the new source, keeping progress where supported.", "切换后继续下载，支持续传的文件会保留进度。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FDivider {}
                        GridLayout {
                            // The button goes under the words when beside them a word would have to break.
                            Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                            columns: fitsBeside(parent.width - speedTestButton.implicitWidth - columnSpacing, speedTitle.text, speedNote.text) ? 2 : 1
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { id: speedTitle; text: t("Connection speed", "连接速度"); Layout.fillWidth: true }
                                FText { id: speedNote; text: s.probe.status === "running" ? t("Testing sources: {done}/{total}", "正在测速：{done}/{total}", {done: s.probe.progress?.done || 0, total: s.probe.progress?.total || "…"}) : t("Compare how fast each download source is.", "比较本机下载源速度。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            }
                            FButton { id: speedTestButton; objectName: "speedTestButton"; text: s.probe.status === "running" ? t("Testing…", "测速中…") : t("Test speed", "测速"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.probe.status !== "running"; onClicked: backend.speedTest() }
                        }
                        FText { visible: !!s.probe.error; text: s.probe.error || ""; font.pixelSize: theme.micro; color: theme.danger; Layout.fillWidth: true }
                        FText { visible: !!s.probe.network_unavailable; text: t("No sources reachable. Check your network or connection mode.", "下载源均无法连接，请检查网络或切换连接模式。"); font.pixelSize: theme.micro; color: theme.danger; Layout.fillWidth: true }
                        Repeater {
                            model: s.speeds
                            delegate: RowLayout {
                                required property var modelData
                                Layout.fillWidth: true; Layout.preferredHeight: 26; spacing: 12
                                FText { text: modelData.group; color: theme.muted; font.pixelSize: theme.micro; Layout.preferredWidth: 96 }
                                FText { text: modelData.source; font.pixelSize: theme.micro; Layout.fillWidth: true; elide: Text.ElideRight; maximumLineCount: 1 }
                                FText { text: modelData.ok ? modelData.rate : t("Unavailable", "不可用"); color: modelData.ok ? theme.success : theme.disabled; font.pixelSize: theme.micro; font.weight: Font.Medium }
                            }
                        }
                    }
                    FGroup {
                        Layout.fillWidth: true; title: t("Connection", "连接模式")
                        FSegmented {
                            // A keyboard choice is picked where the keys stop: each pick tests and switches the connection.
                            id: proxyModeChoice; objectName: "proxyMode"; settle: 500; Layout.fillWidth: true; current: s.proxy_mode
                            onPicked: function(value) { backend.selectProxyMode(value) }
                            options: [{value: "auto", label: t("Auto (recommended)", "自动（推荐）")}, {value: "proxy", label: t("Proxy only", "仅代理")}, {value: "direct", label: t("Direct only", "仅直连")}]
                        }
                        GridLayout {
                            visible: s.proxy_mode !== "direct"; Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 6
                            // Beside its name while what the empty field says is seen whole, else under it.
                            columns: bodyMetrics.advanceWidth(proxyField.placeholderText) + 32 <= parent.width - Math.max(72, proxyName.implicitWidth) - columnSpacing ? 2 : 1
                            FText { id: proxyName; text: t("Proxy address", "代理地址"); color: theme.muted; font.pixelSize: theme.micro; Layout.minimumWidth: 72 }
                            // Taken where it is left or with Return; what the person types stays when it is no address.
                            FField { id: proxyField; objectName: "proxyAddress"; Layout.fillWidth: true; value: s.field_error.key === "proxy_address" ? undefined : s.proxy_address; placeholderText: t("Use the system proxy", "沿用系统代理"); Accessible.name: t("Proxy address", "代理地址")
                                     onEditingFinished: if (text !== s.proxy_address) backend.edit("proxy_address", text) }
                        }
                        FText { id: proxyWrong; objectName: "proxyAddressError"; readonly property bool wrong: s.proxy_mode !== "direct" && s.field_error.key === "proxy_address"; visible: wrong; text: wrong ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText {
                            objectName: "proxyAddressNote"; visible: !proxyWrong.wrong      // one line at a time: what is wrong takes its place
                            text: s.proxy_mode === "proxy" && s.proxy_address ? t("Always download through this proxy. No direct fallback.", "始终通过这个代理下载，不尝试直连。") : s.proxy_mode === "proxy" ? t("Use the current proxy. No direct fallback.", "沿用当前代理，不尝试直连。") : s.proxy_mode === "direct" ? t("Download directly, ignoring proxies.", "忽略代理，直接下载。") : t("Compare proxy and direct connections automatically.", "自动测速，择优使用代理或直连。")
                            color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                        }
                    }
                    FGroup {
                        id: ownGroup; objectName: "downloadsAdvanced"; folds: true
                        Layout.fillWidth: true; title: t("Advanced", "高级")
                        // The names stand in one column, the boxes in the next; a name that leaves its box too little room goes over it.
                        readonly property real names: Math.max(72, limitRow.nameWidth, connectionsRow.nameWidth, mirrorName.implicitWidth, tokenName.implicitWidth)
                        readonly property int across: width - 2 * padX - names - 12 >= 240 ? 2 : 1
                        FNumberRow { id: limitRow; key: "speed_limit"; name: t("Download speed limit", "下载限速"); none: t("No limit", "不限"); unit: "MB/s"; names: ownGroup.names; across: ownGroup.across }
                        FNumberRow { id: connectionsRow; key: "connections"; name: t("Connections", "连接数"); none: t("Automatic", "自动"); unit: ""; names: ownGroup.names; across: ownGroup.across }
                        GridLayout {
                            Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 6; columns: ownGroup.across
                            FText { id: mirrorName; text: t("Mirror address", "镜像地址"); color: theme.muted; font.pixelSize: theme.micro; verticalAlignment: Text.AlignVCenter; wrapMode: Text.NoWrap
                                    Layout.alignment: Qt.AlignTop; Layout.preferredWidth: ownGroup.across === 2 ? ownGroup.names : implicitWidth; Layout.preferredHeight: ownGroup.across === 2 ? mirrorField.height : implicitHeight }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 6
                                // Taken where it is left or with Return; what the person types stays when it is no address.
                                FField { id: mirrorField; objectName: "mirrorAddress"; readonly property bool refused: s.field_error.key === "mirror_address"; wrong: refused || s.mirror_said === "away"
                                         Layout.fillWidth: true; value: refused ? undefined : s.mirror_address; placeholderText: "https://"; Accessible.name: mirrorName.text
                                         onEditingFinished: if (text !== s.mirror_address || refused) backend.edit("mirror_address", text) }
                                FText { objectName: "mirrorAddressSaid"; visible: !!text; Layout.fillWidth: true; font.pixelSize: theme.micro; color: mirrorField.wrong ? theme.danger : theme.muted
                                        text: mirrorField.refused ? s.field_error.message : s.mirror_said === "away" ? t("This address could not be reached", "无法连接这个地址")
                                            : s.mirror_said === "other_file" ? t("The files at this address do not match the list; another source is used", "这个地址的文件与清单不符，已改用其他下载源") : "" }
                            }
                        }
                        GridLayout {
                            Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 6; columns: ownGroup.across
                            FText { id: tokenName; text: t("Access token", "访问令牌"); color: theme.muted; font.pixelSize: theme.micro; verticalAlignment: Text.AlignVCenter; wrapMode: Text.NoWrap
                                    Layout.alignment: Qt.AlignTop; Layout.preferredWidth: ownGroup.across === 2 ? ownGroup.names : implicitWidth; Layout.preferredHeight: ownGroup.across === 2 ? tokenField.height : implicitHeight }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 6
                                FField {
                                    id: tokenField; objectName: "accessToken"; Layout.fillWidth: true; echoMode: TextInput.Password; rightPadding: tokenLinkButton.width; readonly property bool refused: s.field_error.key === "token" && (!!text || !s.token_set); wrong: refused
                                    placeholderText: s.token_set ? "••••••••" : "hf_…"; placeholderTextColor: s.token_set ? theme.text : theme.disabled; enabled: !s.busy; onEditingFinished: if (text || !s.token_set) backend.edit("token", text)      // left empty is no “clear”: that has its key
                                     Accessible.name: tokenName.text; Accessible.description: s.token_set ? t("Token set for this session", "本次已设置令牌") : ""
                                    FButton { id: tokenLinkButton; objectName: "tokenLinkButton"; text: s.token_set ? t("Clear", "清除") : t("Get a token ↗", "获取令牌 ↗"); flat: true; link: !s.token_set; singleLine: true      // taking it away is no call to act
                                              leftPadding: 14; rightPadding: 14; width: contentItem.implicitWidth + 28; height: parent.height; anchors.right: parent.right; font.pixelSize: theme.micro
                                              onClicked: { if (s.token_set) { tokenField.text = ""; backend.edit("token", "") } else backend.link("https://huggingface.co/settings/tokens") } }
                                }
                                FText { objectName: "tokenError"; visible: tokenField.refused; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            }
                        }
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true; visible: settingsTab === "general"; spacing: 24
                    FGroup {
                        Layout.fillWidth: true; title: t("General", "通用")
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            FText { objectName: "settingsLanguageLabel"; text: t("Interface language", "界面语言") + (languageFromFile ? " · Language" : ""); Layout.fillWidth: true }
                            FLanguage {
                                objectName: "settingsLanguage"
                                Layout.preferredWidth: implicitWidth; Layout.preferredHeight: implicitHeight
                                languages: s.languages || []; setting: s.language_setting || "auto"; shown: win.uiLanguage; system: s.system_language || win.uiLanguage
                                t: win.t
                                onPicked: function(value) { backend.edit("language", value) }
                            }
                        }
                        FDivider {}
                        GridLayout {
                            // Beside the words while they fit; under them in a narrow window.
                            objectName: "updatesRow"
                            Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                            // The link is one line, so it needs its whole width there.
                            columns: parent.width - checkUpdatesButton.implicitWidth - columnSpacing >= Math.ceil(Math.max(updatesTitle.implicitWidth, updatesNote.implicitWidth)) + 1 ? 2 : 1
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { id: updatesTitle; text: t("Updates", "更新"); Layout.fillWidth: true }
                                FButton {
                                    id: updatesNote; objectName: "releaseNotesLink"
                                    // As wide as its words where they fit, never holding the row wider than the card.
                                    Layout.fillWidth: true; Layout.maximumWidth: implicitWidth
                                    leftPadding: 0; text: t("Version & release notes", "版本与更新说明") + " · " + releaseVersion(currentRelease); link: true; flat: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; Layout.alignment: Qt.AlignLeft; onClicked: releaseNotesOpen = true }
                            }
                            FButton { id: checkUpdatesButton; objectName: "checkUpdatesButton"; text: s.update.check_requested ? s.update.check_text : t("Check for updates", "检查更新"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: { manualUpdate = true; backend.checkUpdates("") } }
                        }
                        GridLayout {
                            // After going back to this version, until the person updates. The key stands under the words where both do not fit.
                            objectName: "updatesStoppedRow"
                            visible: !!s.update.automatic && s.update.automatic.available === true && s.update.automatic.resumes === true; Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                            columns: parent.width - resumeUpdatesButton.implicitWidth - columnSpacing >= Math.min(updatesStoppedNote.implicitWidth, parent.width * .5) ? 2 : 1
                            FText { id: updatesStoppedNote; objectName: "updatesStoppedNote"; text: t("FreeVideo stays on this version and does not update by itself.", "已停在这个版本，不会自动更新。"); Layout.fillWidth: true }
                            FButton { id: resumeUpdatesButton; objectName: "resumeUpdatesButton"; text: t("Resume automatic updates", "恢复自动更新"); leftPadding: win.narrow ? 8 : 16; rightPadding: leftPadding; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.action("resume-updates", false) }
                        }
                        Repeater {
                            // The version before this one, and the one before that.
                            model: ["back", "earlier"]
                            ColumnLayout {
                                id: wayBack
                                required property string modelData
                                readonly property bool first: modelData === "back"
                                readonly property string version: (first ? s.previous_version : s.earlier_version) || ""
                                readonly property var move: versionSwitching && (s.version_switch.direction || "back") === modelData ? s.version_switch : null
                                readonly property var failure: versionSwitching || refused ? null : backFailure(modelData)
                                readonly property bool checking: s.version_checking && askedWay === modelData
                                // Held back by something running, said here until that has ended.
                                readonly property string refused: !s.version_refused || s.version_refused.direction !== modelData || versionSwitching ? ""
                                    : s.version_refused.reason === "video" ? t("A video is generating. Try again when it finishes.", "视频正在生成，完成后再试。")
                                    : t("A background task is running. You can do this when it finishes.", "后台正在忙，完成后可以操作")
                                readonly property bool confirming: confirmingWay === modelData
                                // FreeVideo is open now and the older version opens it again by itself.
                                readonly property bool starts: !!s.update.rollback && s.update.rollback[modelData + "_starts"] === true
                                readonly property real download: s.update.rollback && s.update.rollback[modelData + "_download"] ? s.update.rollback[modelData + "_download_bytes"] || 0 : 0
                                // Of the video model, which that version does not find here; and what the disk lacks for all of it.
                                readonly property real models: s.update.rollback ? s.update.rollback[modelData + "_model_bytes"] || 0 : 0
                                readonly property real shortOf: s.update.rollback ? s.update.rollback[modelData + "_short_bytes"] || 0 : 0
                                readonly property string modelsNote: models > 0 ? [t("To make videos, this version needs another download of about {size}.", "这个版本要另外下载约 {size}，才能生成视频。", {size: bytes(download + models)}),
                                    shortOf > 0 ? t("{short} more disk space is needed.", "磁盘还差 {short}。", {short: bytes(shortOf)}) : ""].filter(Boolean).map(line => (uiLanguage.indexOf("zh") === 0 ? "" : " ") + line).join("") : ""
                                function go() {
                                    confirmingWay = ""; askedWay = modelData
                                    backend.action((first ? "previous-version" : "earlier-version"), false)
                                }
                                visible: !!version; Layout.fillWidth: true; spacing: parent.spacing
                                FDivider {}
                                RowLayout {
                                    objectName: wayBack.first ? "previousVersionRow" : "earlierVersionRow"
                                    Layout.fillWidth: true; spacing: 16
                                    ColumnLayout {
                                        Layout.fillWidth: true; spacing: 2
                                        FText { text: wayBack.first ? t("Previous version · {version}", "上一个版本 · {version}", {version: wayBack.version}) : t("Earlier version", "更早的版本") + " · " + wayBack.version; Layout.fillWidth: true }
                                        FText {
                                            objectName: wayBack.first ? "previousVersionNote" : "earlierVersionNote"
                                            text: wayBack.move && wayBack.move.phase === "downloading" && !wayBack.move.preparing ? (percent(wayBack.move) ? t("Downloading {version} · {percent}", "正在下载 {version} · {percent}", {version: wayBack.move.version, percent: percent(wayBack.move)}) : t("Downloading {version}", "正在下载 {version}", {version: wayBack.move.version}))
                                                : wayBack.move && wayBack.move.preparing && wayBack.move.done > 0 ? (wayBack.move.starts ? t("Going back to {version} · {percent}. FreeVideo restarts on its own when this is done.", "正在退回到 {version} · {percent}，完成后 FreeVideo 会自动重启。", {version: wayBack.move.version, percent: percent(wayBack.move)})
                                                    : t("Going back to {version} · {percent}. Then click Start FreeVideo.", "正在退回到 {version} · {percent}，完成后点击“启动 FreeVideo”。", {version: wayBack.move.version, percent: percent(wayBack.move)}))
                                                : wayBack.move ? (wayBack.move.starts ? t("Going back to {version}. FreeVideo restarts on its own when this is done.", "正在退回到 {version}，完成后 FreeVideo 会自动重启。", {version: wayBack.move.version})
                                                    : t("Going back to {version}. When this is done, click Launch FreeVideo in the launcher.", "正在退回到 {version}，完成后请在启动器中点击“启动 FreeVideo”。", {version: wayBack.move.version}))
                                                : wayBack.refused && !wayBack.confirming ? wayBack.refused
                                                : wayBack.failure ? wayBack.failure.text
                                                : wayBack.confirming ? (wayBack.starts ? t("Models and videos are kept. FreeVideo restarts on its own afterwards.", "模型和视频都会保留。退回后 FreeVideo 会自动重启。")
                                                    : t("Models and videos are kept. Afterwards, start FreeVideo from the launcher.", "模型和视频都会保留。退回后请在启动器中启动 FreeVideo。")) + (s.update.automatic && s.update.automatic.available && s.update.automatic.on ? (uiLanguage.indexOf("zh") === 0 ? "" : " ") + t('"Update automatically" will be turned off.', "“自动更新”会关闭。") : "") + wayBack.modelsNote
                                                : wayBack.download + wayBack.models > 0 ? t("Download about\u00a0{size}", "需下载约\u00a0{size}", {size: bytes(wayBack.download + wayBack.models)})
                                                : t("Go back to the version you used before. Models and videos are kept.", "回到之前使用的版本。模型和视频都会保留。")
                                            font.pixelSize: theme.micro; color: wayBack.failure ? theme.danger : theme.muted; Layout.fillWidth: true
                                        }
                                    }
                                    FButton {
                                        readonly property string title: t("Go back", "回到此版本")
                                        readonly property bool opened: !!wayBack.failure && reportOpened(wayBack.failure.text + "\n" + wayBack.failure.report, title)
                                        objectName: wayBack.first ? "previousVersionReport" : "earlierVersionReport"
                                        implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                        visible: !!wayBack.failure && !!wayBack.failure.report
                                        text: opened ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !opened; flat: true
                                        onClicked: backend.reportProblem(plainText(wayBack.failure.text) + "\n" + wayBack.failure.report, plainText(title))
                                    }
                                    FButton {
                                        // Until the switch itself begins: this version stays as it is.
                                        objectName: wayBack.first ? "previousVersionCancel" : "earlierVersionCancel"
                                        implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                        visible: !!wayBack.move && wayBack.move.phase === "downloading"
                                        text: t("Cancel", "取消")
                                        onClicked: backend.action("cancel-version", false)
                                    }
                                    FButton {
                                        objectName: wayBack.first ? "previousVersionButton" : "earlierVersionButton"
                                        implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                        // While it can still be cancelled there is that one key; how far it is stands in the words.
                                        visible: !wayBack.move || wayBack.move.phase !== "downloading"
                                        text: wayBack.move ? t("Switching…", "正在切换…") : wayBack.checking ? t("Checking…", "正在检查…")
                                            : wayBack.failure ? t("Retry", "重试")
                                            : wayBack.confirming ? t("Confirm", "确认退回") : t("Go back", "回到此版本")
                                        enabled: !s.busy && !versionSwitching && !s.version_checking
                                        onClicked: {
                                            if ((!wayBack.failure || wayBack.again > 0) && !wayBack.confirming) { confirmingWay = wayBack.modelData; confirmReset.restart(); return }
                                            wayBack.go()
                                        }
                                    }
                                }
                            }
                        }
                        ColumnLayout {
                            // An installation from offline packages has no way back: the row says so and has no button.
                            objectName: "offlineVersionRow"
                            visible: !!(s.update.rollback && s.update.rollback.offline); Layout.fillWidth: true; spacing: parent.spacing
                            FDivider {}
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { text: t("Previous version", "上一个版本"); Layout.fillWidth: true }
                                FText {
                                    objectName: "offlineVersionNote"; Layout.fillWidth: true; color: theme.muted; font.pixelSize: theme.micro
                                    text: t("Offline installations cannot go back to an earlier version yet.", "离线安装暂不支持退回。")
                                }
                            }
                        }
                        FDivider {}
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { text: t("Download cache", "下载缓存"); Layout.fillWidth: true }
                                FText {
                                    objectName: "cleanupStatus"; Layout.fillWidth: true; font.pixelSize: theme.micro
                                    color: s.cleanup.status === "error" ? theme.danger : s.cleanup.status === "complete" && !s.cleanup.skipped && s.cleanup.released_bytes > 0 ? theme.success : theme.muted
                                    text: s.cleanup.status === "scanning" ? t("Checking…", "正在检查…") :
                                        s.cleanup.status === "cleaning" ? t("Cleaning…", "正在清理…") :
                                        s.cleanup.status === "ready" ? (s.cleanup.bytes > 0 ? t("About {size} can be freed. Models, environments and videos are kept.", "约 {size} 可清理，保留模型、运行环境和视频。", {size: bytes(s.cleanup.bytes)}) : t("Nothing to clean", "暂无可清理的下载缓存")) :
                                        s.cleanup.status === "complete" ? (s.cleanup.in_use ? t("Freed {size}. Some files are in use and were kept.", "已释放 {size}。部分文件正在使用，已保留。", {size: bytes(s.cleanup.released_bytes || 0)}) :
                                                              s.cleanup.skipped ? t("Freed {size}. Some files changed; check again.", "已释放 {size}。部分文件已变化，请重新检查。", {size: bytes(s.cleanup.released_bytes || 0)})
                                                              : t("Freed {size}.", "已释放 {size}。", {size: bytes(s.cleanup.released_bytes || 0)})) :
                                        s.cleanup.status === "busy" ? t("Another task is using these files. Try again when it finishes.", "其他任务正在使用这些文件，完成后可重试。") :
                                        s.cleanup.status === "error" ? (s.cleanup.message || t("Cleanup could not finish. Check again to retry.", "清理未完成，可重新检查后再试。")) :
                                        t("Installation files kept for repairs. Models, environments and videos are never removed.", "安装时缓存的文件，清理时不会删除模型、运行环境和视频。")
                                }
                            }
                            FButton {
                                objectName: "scanCacheButton"; visible: !(s.cleanup.status === "ready" && s.cleanup.bytes > 0)
                                text: s.cleanup.status === "idle" ? t("Check", "检查") : t("Check again", "重新检查")
                                implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                enabled: s.can_cleanup && ["scanning", "cleaning"].indexOf(s.cleanup.status) < 0
                                onClicked: backend.cleanupDownloads(false)
                            }
                            FButton {
                                objectName: "clearCacheButton"; visible: s.cleanup.status === "ready" && s.cleanup.bytes > 0
                                text: t("Clean…", "清理…"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                enabled: s.can_cleanup; onClicked: cleanupConfirm = true
                            }
                        }
                        FText { visible: !!s.cleanup.error; text: s.cleanup.error || ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                    }
                    FGroup {
                        Layout.fillWidth: true; title: t("Storage", "存储")
                        visible: !!s.archives || !!s.archives_done || !!s.archives_failed || ["available", "low-disk", "downloading", "downloaded", "switching", "releasing", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0
                        RowLayout {
                            objectName: "archivesStorageRow"
                            visible: !!s.archives
                            spacing: 12; Layout.fillWidth: true
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { objectName: "archivesStorageTitle"; text: t("Offline package ZIPs", "离线包压缩包"); Layout.fillWidth: true }
                                FText { objectName: "archivesStorageOffer"; text: s.archives || ""; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            }
                            FButton { objectName: "deleteArchives"; visible: !confirmArchives; text: s.archives_busy ? t("Deleting…", "正在删除…") : t("Delete", "删除"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.can_delete_archives; onClicked: confirmArchives = true }
                        }
                        // The user's own files, and not recoverable: confirm in place.
                        RowLayout {
                            visible: !!s.archives && confirmArchives; spacing: 8; Layout.fillWidth: true
                            FText { objectName: "archivesConfirm"; text: s.archives_confirm || ""; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            FButton { objectName: "confirmDeleteArchives"; text: t("Delete", "删除"); danger: true; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.can_delete_archives; onClicked: { confirmArchives = false; backend.action("delete_archives", false) } }
                            FButton { objectName: "cancelDeleteArchives"; text: t("Cancel", "取消"); flat: true; implicitHeight: theme.heightSm; enabled: !s.archives_busy; onClicked: confirmArchives = false }
                        }
                        FText { objectName: "archivesStorageDone"; visible: !!s.archives_done; text: s.archives_done || ""; color: theme.success; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText { objectName: "archivesStorageFailed"; visible: !!s.archives_failed; text: s.archives_failed || ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        RowLayout {
                            objectName: "modelStorageRow"
                            visible: ["available", "low-disk", "downloading", "downloaded", "switching", "releasing", "releasable", "complete", "failed"].indexOf(upgrade.status) >= 0 && !(fastModelAsked && backend.accelShown)
                            Layout.fillWidth: true; spacing: 12
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { text: t("Video model", "视频模型"); Layout.fillWidth: true }
                                FText {
                                    objectName: "modelStorageStatus"; Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.muted; wrapMode: Text.WordWrap
                                    text: upgrade.status === "available" && upgradeForFast
                                                ? t("A model that supports the Fast level: about {size} to download; on this GPU, the other levels are about 6–8% slower with it.",
                                                    "支持极速档的模型：下载约 {size}；在这张显卡上，换用后其他档位约慢 6–8%。", {size: bytes(upgrade.download_bytes)})
                                        : upgrade.status === "available" ? (upgrade.release_bytes
                                                ? t("A faster model is available: about {size} to download, about {freed} freed afterwards.", "有更快的模型：下载约 {size}，完成后删除旧模型，释放约 {freed}。",
                                                    {size: bytes(upgrade.download_bytes), freed: bytes(upgrade.release_bytes)})
                                                : t("A faster model is available: about {size} to download.", "有更快的模型：下载约 {size}。", {size: bytes(upgrade.download_bytes)}))
                                        : upgrade.status === "releasable" ? (oldModelOnly
                                                ? t("The old model is no longer used; about {size} can be freed.", "旧模型已不再使用，删除可释放约 {size}。", {size: bytes(upgrade.release_bytes)})
                                                : t("Unused model files: about {size}", "没在使用的模型文件约 {size}", {size: bytes(upgrade.release_bytes)}))
                                        : upgradeHeadline()
                                }
                            }
                            FButton {
                                objectName: "modelStorageButton"; visible: upgrade.status === "available" || upgrade.status === "releasable"
                                text: upgrade.status === "releasable" ? t("Remove…", "删除…") : upgradeForFast ? t("Switch model", "更换模型") : t("Upgrade", "升级")
                                implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                enabled: s.can_manage && !upgrade.busy
                                onClicked: upgrade.status === "releasable" ? releaseConfirm = true : backend.upgradeModel()
                            }
                        }
                    }
                    // Mac generation shares unified memory and has no compatibility levels.
                    FGroup {
                        Layout.fillWidth: true; title: t("Local network", "局域网")
                        FSwitch { id: lanAccess; objectName: "lanAccessSwitch"; Layout.fillWidth: true; text: t("LAN access", "局域网访问"); checked: !!s.form.lan_access; enabled: !s.busy; onToggled: backend.edit("lan_access", checked) }
                        // Only where LAN access was opened on one address of this computer.
                        Flow {
                            objectName: "lanOneAddress"; visible: !!s.form.lan_access && !!s.lan_one; Layout.fillWidth: true; spacing: 12
                            FText { objectName: "lanOneText"; text: s.lan_one_away ? t("%1 is no longer an address of this computer. Other devices cannot open FreeVideo.", "%1 已不是这台电脑的地址，其他设备打不开").arg(s.lan_one || "") : t("Other devices can only use %1", "其他设备只能用 %1 打开").arg(s.lan_one || ""); color: s.lan_one_away ? theme.warning : theme.text; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width); height: Math.max(20, implicitHeight); verticalAlignment: Text.AlignVCenter }
                            FButton { objectName: "lanEveryAddress"; text: t("Use all addresses", "改为所有地址"); link: true; flat: true; flushLeft: true; implicitHeight: 20; font.pixelSize: theme.micro; enabled: !s.busy; onClicked: backend.edit("lan_every", true) }
                        }
                        FText { objectName: "lanAccessMessage"; text: s.lan_message || ""; visible: !!text; color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText { objectName: "lanAccessHint"; text: s.lan_password_set ? t("When on, other devices on the same network can open FreeVideo with the link below and enter the password the first time.", "开启后，同一网络中的其他设备可以用下面的链接打开 FreeVideo，第一次打开时要输入密码。") : t("When on, other devices on the same network can open FreeVideo with the link below. Anyone with the link can use it, so keep it private.", "开启后，同一网络中的其他设备可以用下面的链接打开 FreeVideo。拿到链接的人都能使用，请勿公开。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        // The Chinese line breaks after the comma, keeping the second half whole.
                        Flow {
                            objectName: "lanFirewallHint"
                            visible: Qt.platform.os === "windows" && !!s.form.lan_access && !s.lan_one_away && !(s.lan_qr && s.lan_qr.length > 0)
                            Layout.fillWidth: true
                            // The whole sentence in English (and in a language file that translates it whole); Chinese
                            // has two halves, each through t(), the second only where the first stops at the comma.
                            FText { objectName: "lanFirewallFirst"; text: t("Windows will ask for permission. Check \"Private networks\", then click \"Allow access\".", "Windows 会弹出确认框，"); color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width); wrapMode: Text.WordWrap }
                            FText { objectName: "lanFirewallSecond"; text: t("Check \"Private networks\", then click \"Allow access\".", "请勾选“专用网络”，再点“允许访问”。"); visible: uiLanguage.indexOf("zh") === 0; color: theme.muted; font.pixelSize: theme.micro; width: Math.min(implicitWidth, parent.width); wrapMode: Text.WordWrap }
                        }
                        GridLayout {
                            id: lanQrRow; objectName: "lanQrRow"
                            visible: !!s.lan_qr && s.lan_qr.length > 0
                            Layout.fillWidth: true; columnSpacing: 16; rowSpacing: 12
                            // The minimum launcher width stacks the code above its text.
                            columns: parent.width < 460 ? 1 : 2
                            FQrCode { objectName: "lanQr"; rows: s.lan_qr || []; Layout.alignment: Qt.AlignTop }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 10
                                FText { objectName: "lanQrHint"; text: t("Connect your phone to the same Wi-Fi, then scan with its camera. You can also copy the link to another device.", "手机连同一个 Wi-Fi 后用相机扫码，也可以复制链接到其他设备打开。"); Layout.fillWidth: true }
                                RowLayout {
                                    Layout.fillWidth: true; spacing: 8
                                    FField { objectName: "lanQrLink"; Layout.fillWidth: true; readOnly: true; text: firstLanLink(); onTextChanged: cursorPosition = 0; Component.onCompleted: cursorPosition = 0 }
                                    FButton { objectName: "lanQrCopy"; text: t("Copy link", "复制链接"); onClicked: backend.copy(firstLanLink()) }
                                }
                            }
                        }
                        Repeater {
                            // More than one network address: the others stay available.
                            model: (s.access_links || []).slice(1)
                            delegate: RowLayout {
                                required property string modelData
                                Layout.fillWidth: true; spacing: 8
                                FField { Layout.fillWidth: true; readOnly: true; text: modelData; onTextChanged: cursorPosition = 0; Component.onCompleted: cursorPosition = 0 }
                                FButton { text: t("Copy link", "复制链接"); onClicked: backend.copy(modelData) }
                            }
                        }
                        FDivider { visible: lanPasswordRow.visible }
                        ColumnLayout {
                            id: lanPasswordRow; objectName: "lanPasswordRow"
                            onVisibleChanged: if (!visible) lanPasswordEditing = false
                            visible: !!s.form.lan_access && !!s.lan_password_available
                            Layout.fillWidth: true; spacing: 10
                            GridLayout {
                                Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                                columns: lanPasswordRow.parent.width < 460 ? 1 : 2
                                ColumnLayout {
                                    Layout.fillWidth: true; spacing: 2
                                    FText { text: t("Password", "密码"); Layout.fillWidth: true }
                                    FText { text: t("Optional. Once set, other devices enter it the first time they open FreeVideo. Not needed on this computer.", "可选。设置后，其他设备第一次打开时要输入，本机不用。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                                }
                                RowLayout {
                                    visible: !lanPasswordEditing
                                    Layout.alignment: Qt.AlignRight | Qt.AlignVCenter; spacing: 8
                                    FText { objectName: "lanPasswordStatus"; text: s.lan_password_set ? t("On", "已设置") : t("Not set", "未设置"); color: theme.muted }
                                    FButton { objectName: "lanPasswordSet"; visible: !s.lan_password_set; text: t("Set password", "设置密码"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: !lanPasswordEditing; onClicked: { lanPasswordEditing = true; lanPasswordShown = false; lanPasswordInput.text = ""; lanPasswordInput.forceActiveFocus() } }
                                    FButton { objectName: "lanPasswordChange"; visible: s.lan_password_set; text: t("Change", "修改"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: !lanPasswordEditing; onClicked: { lanPasswordEditing = true; lanPasswordShown = false; lanPasswordInput.text = ""; lanPasswordInput.forceActiveFocus() } }
                                    FButton { objectName: "lanPasswordRemove"; visible: s.lan_password_set; text: t("Remove", "移除"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: { lanPasswordEditing = false; backend.removeLanPassword() } }
                                }
                            }
                            GridLayout {
                                objectName: "lanPasswordEditor"
                                visible: lanPasswordEditing; Layout.fillWidth: true; columnSpacing: 8; rowSpacing: 8
                                columns: lanPasswordRow.parent.width < 460 ? 1 : 2
                                FField {
                                    id: lanPasswordInput; objectName: "lanPasswordField"; Layout.fillWidth: true
                                    echoMode: lanPasswordShown ? TextInput.Normal : TextInput.Password
                                    rightPadding: 40
                                    Accessible.name: t("Password", "密码")
                                    onAccepted: if (text.length >= (s.lan_password_min || 6)) lanPasswordSave.clicked()
                                    FButton {
                                        objectName: "lanPasswordEye"; flat: true; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                                        width: 36; height: parent.height - 8; leftPadding: 0; rightPadding: 0
                                        Accessible.name: lanPasswordShown ? t("Hide", "隐藏") : t("Show", "显示")
                                        contentItem: FIcon { kind: lanPasswordShown ? "eyeoff" : "eye"; ink: theme.muted; implicitWidth: 16; implicitHeight: 16 }
                                        onClicked: lanPasswordShown = !lanPasswordShown
                                    }
                                }
                                RowLayout {
                                    Layout.alignment: Qt.AlignRight | Qt.AlignVCenter; spacing: 8
                                    FButton { objectName: "lanPasswordCancel"; text: t("Cancel", "取消"); onClicked: { lanPasswordEditing = false; lanPasswordInput.text = "" } }
                                    FButton { id: lanPasswordSave; objectName: "lanPasswordSave"; primary: true; text: t("Save", "保存"); enabled: lanPasswordInput.text.length >= (s.lan_password_min || 6); onClicked: { backend.setLanPassword(lanPasswordInput.text); lanPasswordInput.text = ""; lanPasswordEditing = false } }
                                }
                            }
                        }
                        FText { objectName: "lanRemedyHint"; visible: Qt.platform.os === "windows" && !!s.form.lan_access; text: t("Phone can't open it? Set this computer's Wi-Fi to \"Private\", then in Windows Security allow Python on private networks under \"Allow an app through firewall\".", "手机打不开？请把电脑连的 Wi-Fi 设为“专用网络”，并在 Windows 安全中心的“允许应用通过防火墙”里勾选 Python 的“专用”。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                    }
                    FGroup {
                        Layout.fillWidth: true; title: t("Compatibility", "兼容性"); visible: Qt.platform.os !== "osx"
                        RowLayout {
                            Layout.fillWidth: true
                            FText { text: t("Level", "档位"); Layout.fillWidth: true }
                            // The level's name: the word before " · " in compatibility.LEVELS.
                            FText { objectName: "compatibilityLevel"; text: s.compatibility.available && s.compatibility.levels && s.compatibility.levels[s.compatibility.level || 0] ? t(s.compatibility.levels[s.compatibility.level || 0].en.split(" · ")[0], s.compatibility.levels[s.compatibility.level || 0].zh.split(" · ")[0]) : ""; color: s.compatibility.available ? theme.accent : theme.disabled; font.weight: Font.DemiBold }
                        }
                        FSlider { objectName: "compatibilitySlider"; Layout.fillWidth: true; from: 0; to: 3; stepSize: 1; value: s.compatibility.level || 0; enabled: s.compatibility.available && !s.busy; snapMode: Slider.SnapAlways; onMoved: backend.compatibilityLevel(Math.round(value)) }
                        FText { objectName: "compatibilityNote"; text: s.compatibility.available ? t("Applies to the next generation; higher levels are slower and may slightly change the picture.", "从下次生成起生效，档位越高越慢，画面可能略有变化。") : s.compatibility.checked ? t("This computer's GPU could not be identified, so the level cannot be changed for now.", "未能识别这台电脑的显卡，暂时不能调整兼容档位。")
                              : t("Available after the hardware check.", "完成硬件检查后可调整。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FDivider {}
                        FSwitch { objectName: "compatibilityAutomatic"; Layout.fillWidth: true; text: t("Raise the level automatically after an unexpected interruption", "异常中断后自动提高兼容档位"); checked: !!s.compatibility.automatic; enabled: s.compatibility.available && !s.busy; onToggled: backend.compatibility(s.compatibility.level, checked) }
                    }
                    FButton { objectName: "licensesLink"; text: t("Qt notices & licenses ↗", "Qt 组件与许可证 ↗"); flat: true; implicitHeight: theme.heightSm; leftPadding: 16; font.pixelSize: theme.micro; onClicked: backend.link("https://doc.qt.io/qt-6/licenses-used-in-qt.html") }
                }
                ColumnLayout {
                    Layout.fillWidth: true; visible: settingsTab === "advanced"; spacing: 24; enabled: s.can_manage
                    FGroup {
                        Layout.fillWidth: true; title: t("Folders · optional", "目录 · 可选"); enabled: !s.portable
                        FText { text: t("Engine folder", "引擎目录"); font.pixelSize: theme.micro; color: theme.muted }
                        RowLayout { Layout.fillWidth: true; spacing: 8; FField { Layout.fillWidth: true; value: s.form.engine; placeholderText: t("Automatic", "自动选择"); onEditingFinished: backend.edit("engine", text) } FButton { objectName: "engineBrowse"; text: t("Browse…", "浏览…"); enabled: s.can_manage; implicitHeight: theme.height + 4; onClicked: backend.browse("engine") } }
                        FText { objectName: "engineError"; visible: s.field_error.key === "engine"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true; wrapMode: Text.WordWrap }
                        FText { text: t("Python environment", "Python 环境"); font.pixelSize: theme.micro; color: theme.muted; Layout.topMargin: 4 }
                        FField { Layout.fillWidth: true; value: s.form.python; placeholderText: Qt.platform.os === "windows" ? t("Path to python.exe", "python.exe 的路径") : t("Path to python", "python 的路径"); onEditingFinished: backend.edit("python", text) }
                    }
                    FGroup {
                        Layout.fillWidth: true; title: t("Server address", "服务地址")
                        FField { objectName: "listenAddress"; Layout.fillWidth: true; value: s.form.url; enabled: !s.form.lan_access; onEditingFinished: backend.edit("url", text) }
                        FText { objectName: "addressError"; visible: s.field_error.key === "url"; text: visible ? s.field_error.message : ""; color: theme.danger; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText { objectName: "listenAddressHint"; text: s.form.lan_access && s.lan_one ? t("Other devices can only use %1. Change it under \"Local network\" in Preferences.", "其他设备只能用 %1 打开，可在“偏好”的“局域网”里改。").arg(s.lan_one) : t("Entering 0.0.0.0 or this computer's LAN IP turns on \"LAN access\"; other devices then need its link.", "填 0.0.0.0 或本机的局域网 IP，会开启“局域网访问”，其他设备要用它的链接打开。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        FText { visible: Qt.platform.os === "windows"; text: t("Windows will ask for permission. Check \"Private networks\", then click \"Allow access\".", "Windows 会弹出确认框，请勾选“专用网络”，再点“允许访问”。"); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        // Programs on other computers (scripts, assistants): off until switched on here, and only while LAN access is on.
                        FDivider { visible: !!s.lan_password_available }
                        FSwitch {
                            objectName: "lanProgramsSwitch"; visible: !!s.lan_password_available; Layout.fillWidth: true
                            text: t("Allow programs on other computers", "允许其他电脑上的程序使用")
                            unavailable: !s.form.lan_access; checked: !unavailable && !!s.lan_programs
                            detail: unavailable ? t("Turn on LAN access under \"Preferences\" first.", "需要先在“偏好”里开启局域网访问。")
                                : s.lan_programs_ended ? t("Off. The old key no longer works; turning this on again makes a new one.", "已关闭，原来的密钥已失效。再次开启会生成新的密钥。")
                                : t("Lets scripts and AI assistants on other computers make images and videos. Opening FreeVideo in a browser does not need this.", "供其他电脑上的脚本和 AI 助手生成图片和视频。用浏览器打开 FreeVideo 不需要开启。")
                            failure: unavailable ? "" : s.lan_programs_message || ""
                            onAsked: goToLanAccess()
                            // What is shown is what was saved, also when saving failed.
                            onToggled: { if (!unavailable) backend.lanPrograms(checked ? "on" : "off"); checked = Qt.binding(function() { return !unavailable && !!s.lan_programs }) }
                        }
                        GridLayout {
                            id: lanPrograms; objectName: "lanProgramsKey"; visible: !!s.lan_password_available && !!s.form.lan_access && !!s.lan_programs
                            onVisibleChanged: if (!visible) lanProgramsReplacing = false
                            Layout.fillWidth: true; columnSpacing: 12; rowSpacing: 8
                            columns: parent.width < 460 ? 1 : 2
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { text: t("Address and connection key", "地址和连接密钥"); Layout.fillWidth: true }
                                FText { objectName: "lanProgramsNote"; text: t("A program with the address and key can make images and videos on this computer, but cannot see your existing creations. Turn this on only in a network you trust.", "拿到地址和密钥的程序可以用这台电脑生成图片和视频，但看不到已有的作品。只在信任的网络中开启。")
                                        color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                            }
                            RowLayout {
                                Layout.alignment: Qt.AlignRight | Qt.AlignVCenter; spacing: 8
                                FButton { objectName: "lanProgramsReplace"; text: t("Replace", "更换"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: lanProgramsReplacing = true }
                                FButton {
                                    id: lanProgramsCopy; objectName: "lanProgramsCopy"; property bool done: false
                                    text: done ? t("Copied", "已复制") : t("Copy", "复制"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1
                                    Layout.minimumWidth: Math.max(lanProgramsCopyWord.width, lanProgramsCopiedWord.width) + leftPadding + rightPadding
                                    enabled: (s.access_links || []).length > 0
                                    onClicked: if (backend.copyLanPrograms()) { done = true; lanProgramsCopyTimer.restart() }
                                    TextMetrics { id: lanProgramsCopyWord; font: lanProgramsCopy.font; text: t("Copy", "复制") }
                                    TextMetrics { id: lanProgramsCopiedWord; font: lanProgramsCopy.font; text: t("Copied", "已复制") }
                                    Timer { id: lanProgramsCopyTimer; interval: 1500; onTriggered: lanProgramsCopy.done = false }
                                }
                            }
                        }
                    }
                    FGroup {
                        Layout.fillWidth: true; title: t("Maintenance", "维护"); enabled: !s.portable
                        FSwitch { Layout.fillWidth: true; text: t("Create a separate environment", "创建独立的运行环境"); checked: s.form.separate; onToggled: backend.edit("separate", checked) }
                        FDivider {}
                        RowLayout {
                            Layout.fillWidth: true; spacing: 16
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                FText { text: t("Repair FreeVideo", "修复 FreeVideo"); Layout.fillWidth: true; color: s.can_repair ? theme.text : theme.disabled }
                                FText {
                                    visible: s.can_repair
                                    text: t("Checks this installation and reinstalls anything missing or changed. Models and videos are kept.", "检查这份安装，重新安装缺失或被改动的部分。模型和视频都会保留。")
                                    font.pixelSize: theme.micro; color: theme.muted; Layout.fillWidth: true
                                }
                            }
                            FButton { objectName: "repairButton"; text: t("Repair", "修复"); enabled: s.can_repair; onClicked: { settingsOpen = false; backend.action("repair", false) } }
                        }
                    }
                }
                Rectangle {
                    visible: !!s.error && !!((s.failure.title || "") + (s.failure.action || s.failure.detail || "")); Layout.fillWidth: true; implicitHeight: settingsError.implicitHeight + 32; radius: theme.radiusMd; color: theme.dangerSubtle; border.color: theme.dangerLine
                    ColumnLayout {
                        id: settingsError; x: 16; y: 16; width: parent.width - 32; spacing: 8
                        FText { objectName: "settingsFailureText"; text: holdNames(s.failure.title + "\n" + (s.failure.action || s.failure.detail)); color: theme.danger; font.pixelSize: theme.micro + 1; Layout.fillWidth: true }
                        FText { objectName: "settingsFailureSources"; visible: !!s.failure.sources; text: sourceLines(s.failure.sources); color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true }
                        TextEdit {
                            objectName: "settingsFailurePath"; visible: !!s.failure.path; text: s.failure.path || ""; font.family: backend.fontFamily
                            readOnly: true; selectByMouse: true; wrapMode: Text.WrapAnywhere; textFormat: TextEdit.PlainText
                            color: theme.muted; font.pixelSize: theme.micro; Layout.fillWidth: true
                            selectionColor: theme.accentDim; selectedTextColor: theme.text
                        }
                        Flow {
                            Layout.fillWidth: true; spacing: 8
                            // The keys the sentence above may name, first; elsewhere they stand on the failure card or at the foot of the page.
                            FButton { objectName: "settingsCopyAddress"; visible: !!s.unopened; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: t("Copy address", "复制地址"); onClicked: backend.copy(s.unopened) }
                            FButton { objectName: "settingsRetry"; visible: !!s.retry_kind && !noRetryCard; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: retryText(); enabled: !s.busy && !s.setup_pending && !backend.folderFix
                                      onClicked: { settingsOpen = false; if (consentMissing) showConsent(); else backend.action("retry", accepted) } }
                            FButton { visible: driverCard; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: t("Open driver download page ↗", "打开驱动下载页 ↗"); onClicked: openDriverPage() }
                            FButton { visible: s.failure.kind === "vc-runtime"; implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; text: t("Download runtime ↗", "下载运行库 ↗"); onClicked: openRuntimePage() }
                            FButton { text: t("Copy details", "复制详情"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.copy(s.error) }
                            FButton { text: t("Export report", "导出报告"); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; enabled: s.report.status !== "running"; onClicked: startReportExport() }
                            FButton { objectName: "settingsReportProblem"; visible: !unsupportedGpu && s.failure.kind !== "engine-folder-denied" && s.failure.kind !== "folder-name-invalid" && s.failure.kind !== "vc-runtime" && s.failure.kind !== "python-file-blocked"; text: reportOpened(s.error, s.failure.title || "") ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题"); enabled: !reportOpened(s.error, s.failure.title || ""); implicitHeight: theme.heightSm; font.pixelSize: theme.micro + 1; onClicked: backend.reportProblem(plainText(s.error), plainText(s.failure.title || "")) }
                        }
                        FText {
                            visible: s.report.status !== "idle" && s.report.status !== "ready"; Layout.fillWidth: true; font.pixelSize: theme.micro; color: theme.muted
                            text: s.report.status === "running" ? t("Exporting full logs…", "正在导出完整日志…") + (s.report.files > 0 ? t(" · {count} files packed", " · 已打包 {count} 个文件", {count: s.report.files}) : "") :
                                s.report.status === "error" ? s.report.error : t("Saved: {path}", "已保存：{path}", {path: s.report.path})
                        }
                    }
                }
            }
        }
    }
}
