import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// A short question with one confirming action.
FPopup {
    id: dialog
    property string title: ""
    property string text: ""
    property string acceptText: "OK"
    property string rejectText: ""
    // A second answer between cancelling and accepting, such as "Exit" beside "Run in background".
    property string altText: ""
    property bool destructive: false
    // An optional box under the text, such as "Don't ask again"; read it in onAccepted / onRejected / onDeclined.
    property string checkText: ""
    property bool checked: false
    // The confirming button takes the keyboard focus, so Enter answers it; left off for a dialog that stops something.
    property bool defaultFocus: false
    signal accepted()
    signal rejected()
    signal alternative()
    // The reject button itself was clicked (Escape and an outside click only emit rejected).
    signal declined()
    // Escape or an outside click counts as the non-confirming answer.
    property bool answered: false
    onAboutToShow: { answered = false; checked = false }
    // Each time it opens, the confirming button has the focus again, wherever Tab had moved it the last time.
    onOpened: if (defaultFocus && !destructive) acceptButton.forceActiveFocus()
    onClosed: if (!answered) rejected()
    // As wide as its buttons need on one row, from 460 up to 560 px and at least 16 px inside each side of the window;
    // past that they stand one above the other. The text wraps at the dialog's own width, never the buttons'.
    // Each shown button and the gap before it (the first gap follows the spacer that right-aligns the row); the layout
    // gives a button its width rounded up.
    readonly property real buttonRow: [rejectButton, altButton, acceptButton].reduce(function(sum, button) {
        // A button is null while the dialog is being taken down, when this binding can still run once.
        return button && button.visible ? sum + Math.ceil(button.implicitWidth) + buttons.columnSpacing : sum }, 0)
    readonly property bool stacked: buttonRow > width - leftPadding - rightPadding
    width: Math.min(Math.max(460, buttonRow + leftPadding + rightPadding), 560, (parent ? parent.width : 500) - 32)
    // Tab moves through the shown buttons in the order they are seen: left to right on one row, top to bottom stacked.
    function nextButton(from, step) {
        var order = (stacked ? [acceptButton, altButton, rejectButton] : [rejectButton, altButton, acceptButton])
            .filter(function(button) { return button && button.visible })
        var index = order.indexOf(from)
        return index < 0 ? null : order[(index + step + order.length) % order.length]
    }
    closePolicy: rejectText ? Popup.CloseOnEscape : Popup.NoAutoClose
    contentItem: ColumnLayout {
        spacing: 12
        FText { text: dialog.title; font.pixelSize: theme.section; font.weight: Font.DemiBold; Layout.fillWidth: true }
        FText { text: dialog.text; color: theme.muted; Layout.fillWidth: true }
        FCheck { objectName: "dialogCheck"; visible: !!dialog.checkText; text: dialog.checkText; checked: dialog.checked; onToggled: dialog.checked = checked; Layout.fillWidth: true; Layout.topMargin: 4 }
        // One row, right-aligned: cancel, the second answer, the confirming one. Stacked, the confirming one is on top.
        GridLayout {
            id: buttons
            objectName: "dialogButtons"
            Layout.fillWidth: true; Layout.topMargin: 12; columnSpacing: 8; rowSpacing: 8
            columns: dialog.stacked ? 1 : 4
            Item { visible: !dialog.stacked; Layout.fillWidth: true; Layout.row: 0; Layout.column: 0 }
            FButton {
                id: rejectButton; Layout.minimumWidth: 88
                visible: !!dialog.rejectText; text: dialog.rejectText; flat: true; onClicked: { dialog.declined(); dialog.close() }
                KeyNavigation.tab: dialog.nextButton(rejectButton, 1); KeyNavigation.backtab: dialog.nextButton(rejectButton, -1)
                Layout.row: dialog.stacked ? 2 : 0; Layout.column: dialog.stacked ? 0 : 1; Layout.fillWidth: dialog.stacked
            }
            FButton {
                id: altButton; Layout.minimumWidth: 88
                objectName: "dialogAltButton"; visible: !!dialog.altText; text: dialog.altText; danger: true; onClicked: { dialog.answered = true; dialog.alternative(); dialog.close() }
                KeyNavigation.tab: dialog.nextButton(altButton, 1); KeyNavigation.backtab: dialog.nextButton(altButton, -1)
                Layout.row: dialog.stacked ? 1 : 0; Layout.column: dialog.stacked ? 0 : 2; Layout.fillWidth: dialog.stacked
            }
            FButton {
                id: acceptButton; Layout.minimumWidth: 88
                objectName: "dialogAcceptButton"
                Layout.row: 0; Layout.column: dialog.stacked ? 0 : 3; Layout.fillWidth: dialog.stacked
                text: dialog.acceptText; primary: !dialog.destructive; danger: dialog.destructive
                focus: dialog.defaultFocus && !dialog.destructive
                KeyNavigation.tab: dialog.nextButton(acceptButton, 1); KeyNavigation.backtab: dialog.nextButton(acceptButton, -1)
                Keys.onReturnPressed: if (focus) clicked()
                Keys.onEnterPressed: if (focus) clicked()
                onClicked: { dialog.answered = true; dialog.accepted(); dialog.close() }
            }
        }
    }
}
