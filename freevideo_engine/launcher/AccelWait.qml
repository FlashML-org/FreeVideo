import QtQuick

// What stands where the acceleration page is not: nothing for the first second, then that it is being opened, and where it could not
// be, that, with what can be done. `failure`: a short name of what went wrong, `at` where in the program: both only for the report.
Item {
    id: root
    objectName: "accelWait"
    property string failure: ""
    property string at: ""
    property int patience: 1000                 // before anything is said: most are open by then
    property int enough: 10000                  // after which one can ask for it once more
    property bool absent: false                 // there is no FreeVideo it could be about: nothing failed
    property bool said: false
    property bool late: false
    readonly property bool failed: failure !== ""
    readonly property string sentence: t("The \"Speed\" page could not be opened.", "“加速”页未能打开。")
    readonly property string about: sentence + "\n" + failure + (at ? " (" + at + ")" : "")
    readonly property bool sent: win.reportOpened(about, title)
    readonly property string title: t("Speed", "加速")
    readonly property bool speaks: failed || said || absent
    signal again()
    onVisibleChanged: { said = false; late = false }
    Timer { interval: root.patience; running: root.visible && !root.said; onTriggered: root.said = true }
    Timer { interval: root.enough; running: root.visible && !root.failed && !root.absent && !root.late; onTriggered: root.late = true }
    function retry() { late = false; said = true; again() }
    // The words stay where they are, whatever comes or goes under them.
    FText {
        id: words
        objectName: "accelWaitWords"; visible: root.speaks; anchors.centerIn: parent; anchors.verticalCenterOffset: -28
        width: Math.min(420, parent.width - 48); horizontalAlignment: Text.AlignHCenter
        text: root.absent ? t("Available after FreeVideo is installed", "安装 FreeVideo 后可以更换") : root.failed ? root.sentence : t("Opening…", "正在打开…")
        color: root.failed ? theme.text : theme.muted
        Accessible.role: Accessible.StaticText; Accessible.name: text
    }
    Row {
        anchors.horizontalCenter: parent.horizontalCenter; anchors.top: words.bottom; anchors.topMargin: 20; spacing: 12
        visible: root.failed || root.late
        FButton { objectName: "accelWaitAgain"; primary: root.failed; text: t("Retry", "重试"); onClicked: root.retry() }
        FButton {
            objectName: "accelWaitReport"; visible: root.failed; text: root.sent ? t("Opened", "已打开") : t("Report a problem", "提交问题"); widthText: t("Report a problem", "提交问题")
            enabled: !root.sent; onClicked: backend.reportProblem(root.about, root.title)
        }
    }
}
