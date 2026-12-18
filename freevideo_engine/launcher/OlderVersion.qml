import QtQuick
import QtQuick.Controls.Basic

// The only window of a start that asks which build to run: an older build was opened while a newer one is ready.
ApplicationWindow {
    id: win
    title: "FreeVideo"
    color: theme.canvas
    visible: true
    // The window is the dialog: 460 wide, as tall as its content, nothing around it to click.
    width: 460; height: ask.implicitHeight
    minimumWidth: 460; maximumWidth: 460; minimumHeight: ask.implicitHeight; maximumHeight: ask.implicitHeight
    font.family: backend.fontFamily
    FDialog {
        id: ask
        title: olderWords.title
        text: olderWords.text
        checkText: olderWords.check
        // Filling the window, the system frame is the outer edge: no card border, corners, shadow or scrim.
        anchors.centerIn: undefined
        x: 0; y: 0; width: win.width
        background: Rectangle { color: theme.canvas }
        Overlay.modal: Item {}
        enter: null; exit: null
        acceptText: olderWords.accept; rejectText: olderWords.reject; defaultFocus: true
        onAccepted: older.answer("new", checked)
        onDeclined: older.answer("old", checked)
        onRejected: older.answer("cancel", false)
    }
    Component.onCompleted: Qt.callLater(ask.open)
    onClosing: older.answer("cancel", false)
}
