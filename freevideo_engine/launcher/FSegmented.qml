import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// One choice from a short list: [{value, label}]. Emits picked(value).
// Segments share the width equally; a raised pill slides to the current one. When the names do not fit that way
// (a narrow window in a long language), each segment takes the width of its name with less padding. When even that
// does not fit, nothing is cut or scrolled: a set of options stands as a list, one per row ("list"); a row of page tabs
// (wrap: "rows") takes two rows of equal tabs when they pair up evenly, else one per row.
Rectangle {
    id: group
    property var options: []
    property string current: ""
    property bool compact: false
    // What to become when the names do not fit on one line: "list" (one option per row) or "rows" (two rows).
    property string wrap: "list"
    // Milliseconds a keyboard choice waits before it is picked, for sets whose choice starts something (a download
    // source): the choice shows at once, and only where the keys stop (or when focus leaves the set) is it picked once.
    property int settle: 0
    signal picked(string value)
    // A keyboard choice not picked yet, shown as chosen meanwhile; cleared when the set's own value reaches it.
    property string pending: ""
    readonly property int currentIndex: {
        var value = pending !== "" ? pending : current
        for (var i = 0; i < options.length; ++i)
            if (options[i].value === value) return i
        return -1
    }
    onCurrentChanged: if (pending === current) pending = ""
    // Pick the waiting choice once; nothing when the keys came back to the set's own value.
    function commit() {
        if (pending === "" || pending === current) { pending = ""; return }
        picked(pending)
        forgetTimer.restart()
    }
    function flush() {
        if (!settleTimer.running) return
        settleTimer.stop()
        commit()
    }
    Timer { id: settleTimer; interval: group.settle; onTriggered: group.commit() }
    // A pick the set's value never followed (a save that failed) stops being shown after a while.
    Timer { id: forgetTimer; interval: 2000; onTriggered: group.pending = "" }
    // Focus went to something outside the set (Tab, a click elsewhere): pick the waiting choice. The view that holds the
    // set calls flush() itself before it closes.
    function focusLeft() {
        for (var i = 0; i < repeater.count; ++i)
            if (repeater.itemAt(i) && repeater.itemAt(i).activeFocus) return
        flush()
    }
    readonly property int roomyPad: compact ? 8 : 12
    readonly property int tightPad: 6
    // The names' own widths as drawn (a Text's implicit width is its whole name, elided or not), in total and the widest.
    readonly property var names: {
        var total = 0, widest = 0
        for (var i = 0; i < repeater.count; ++i) {
            var item = repeater.itemAt(i)
            if (!item) continue
            var w = Math.ceil(item.contentItem.implicitWidth) + 1
            total += w; widest = Math.max(widest, w)
        }
        return {total: total, widest: widest}
    }
    readonly property real room: width - 6
    readonly property real gaps: grid.columnSpacing * Math.max(0, options.length - 1)
    // Equal segments only while the widest name fits its equal share; then names' own widths; then the wrapped forms.
    readonly property string mode: options.length * (names.widest + 2 * roomyPad) + gaps <= room ? "even"
        : names.total + options.length * 2 * tightPad + gaps <= room ? "tight" : wrap
    // Page tabs that do not fit: two rows only when they pair up evenly (four tabs make two by two); otherwise one per row.
    readonly property int columns: mode === "list" ? 1
        : mode === "rows" ? (options.length >= 4 && options.length % 2 === 0 ? options.length / 2 : 1) : Math.max(1, options.length)
    readonly property int lines: Math.ceil(Math.max(1, options.length) / columns)
    readonly property real cell: compact ? theme.heightSm - 10 : theme.heightSm - 4
    // The keyboard: the set is one Tab stop (the chosen one, else the first). A set of choices takes all four arrows, as
    // radio buttons do: ←/↑ the previous choice, →/↓ the next, however it stands. Page tabs (wrap: "rows") take ←/→ on a
    // line, ↑/↓ one per row, and in two rows also ↑/↓ by a row. Home and End go to the ends; moving wraps and chooses.
    readonly property int tabStop: currentIndex >= 0 ? currentIndex : 0
    function keyMove(from, event) {
        var n = options.length, to = -1
        var list = columns === 1 && n > 1
        var choices = wrap !== "rows"
        if (choices && (event.key === Qt.Key_Right || event.key === Qt.Key_Down)) to = (from + 1) % n
        else if (choices && (event.key === Qt.Key_Left || event.key === Qt.Key_Up)) to = (from - 1 + n) % n
        else if (event.key === Qt.Key_Right && !list) to = (from + 1) % n
        else if (event.key === Qt.Key_Left && !list) to = (from - 1 + n) % n
        else if (event.key === Qt.Key_Down && (list || columns < n)) to = (from + (list ? 1 : columns)) % n
        else if (event.key === Qt.Key_Up && (list || columns < n)) to = (from - (list ? 1 : columns) + n * columns) % n
        else if (event.key === Qt.Key_Home) to = 0
        else if (event.key === Qt.Key_End) to = n - 1
        if (to < 0 || n < 2) return
        event.accepted = true
        repeater.itemAt(to).forceActiveFocus(Qt.TabFocusReason)
        if (to === currentIndex) return
        if (settle > 0) { forgetTimer.stop(); pending = options[to].value; settleTimer.restart() }
        else picked(options[to].value)
    }
    implicitHeight: lines * cell + (lines - 1) * grid.rowSpacing + 6
    implicitWidth: Math.max(1, options.length) * (compact ? 48 : 104) + 6
    radius: theme.radiusSm + 1; color: theme.bg; border.color: theme.border
    Rectangle {
        id: thumb
        visible: target !== null
        // The pill sits on the current segment, wherever the segments stand.
        readonly property Item target: group.currentIndex >= 0 && group.currentIndex < repeater.count ? repeater.itemAt(group.currentIndex) : null
        x: grid.x + (target ? target.x : 0); y: grid.y + (target ? target.y : 0)
        width: target ? target.width : 0; height: target ? target.height : 0
        radius: theme.radiusSm - 2; color: theme.hover
        border.color: theme.sheen
        Behavior on x { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        Behavior on y { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
        Behavior on width { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
    }
    GridLayout {
        id: grid
        anchors.fill: parent; anchors.margins: 3; columnSpacing: 2; rowSpacing: 2
        columns: group.columns
        Repeater {
            id: repeater
            model: group.options
            delegate: Button {
                id: segment
                required property var modelData
                required property int index
                readonly property bool active: group.currentIndex === index
                objectName: group.objectName ? group.objectName + "-" + modelData.value : ""
                Layout.fillWidth: true; Layout.preferredHeight: group.cell
                // Even, list and rows: equal widths; tight: each name's own width.
                Layout.preferredWidth: group.mode === "tight" ? contentItem.implicitWidth + leftPadding + rightPadding : 1
                padding: 0; leftPadding: group.mode === "tight" ? group.tightPad : group.roomyPad; rightPadding: leftPadding
                hoverEnabled: true
                // Only one choice of the set takes Tab; the others are reached with the arrow keys (or a click).
                focusPolicy: index === group.tabStop ? Qt.StrongFocus : Qt.ClickFocus
                Keys.onPressed: function(event) { group.keyMove(index, event) }
                onActiveFocusChanged: if (!activeFocus) Qt.callLater(group.focusLeft)
                contentItem: Text {
                    text: segment.modelData.label
                    font.pixelSize: group.compact ? theme.micro : theme.body - 1
                    font.weight: segment.active ? Font.DemiBold : Font.Medium
                    // Every choice reads as text; grey is only for a set that cannot be used now.
                    color: group.enabled ? theme.text : theme.disabled
                    // A list reads from the left, like the rows of a settings list.
                    horizontalAlignment: group.columns === 1 && group.options.length > 1 ? Text.AlignLeft : Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    Behavior on color { ColorAnimation { duration: 120 } }
                }
                background: Rectangle {
                    radius: theme.radiusSm - 2; color: "transparent"
                    border.width: segment.visualFocus ? 2 : 0; border.color: theme.accent
                }
                onClicked: { settleTimer.stop(); group.pending = ""; group.picked(modelData.value) }
                Accessible.role: Accessible.RadioButton
                Accessible.name: modelData.label
                Accessible.checked: active
            }
        }
    }
}
