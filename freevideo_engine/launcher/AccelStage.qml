import QtQuick
import QtQuick.Shapes

// The pieces in use as a pyramid of blocks, the widest at the bottom, each with its name on a thin line to the right. A block
// springs to its seat; one that is put on drops in and one taken off slides away. Which pieces there are, and in what order,
// comes from `layers`; nothing here knows what a piece is. One that does nothing for the video asked for (`idle`) is an outline.
Item {
    id: stage
    property var layers: []             // [{key, title, note, busy, idle, lost}], bottom first
    property string at: ""              // the chosen layer's key
    property bool small: false
    property bool calm: false           // no motion
    required property var tone          // the page's colours
    // What is being dragged: {key, title, x, y, inside, has}; x and y are this item's own. `seat`: where a new piece would stand.
    property var drag: null
    signal picked(string key)
    signal removeAsked(string key)

    readonly property real base: 5
    readonly property real shrink: .68
    readonly property real unit: 75
    readonly property real tilt: Math.sin(Math.atan(.86 / Math.SQRT2))
    readonly property real thick: .78 * Math.cos(Math.atan(.86 / Math.SQRT2)) * unit
    readonly property int most: 6        // pictures there are, less one
    FontMetrics { id: bold; font.family: backend.fontFamily; font.pixelSize: 18; font.weight: Font.Bold }
    FontMetrics { id: slim; font.family: backend.fontFamily; font.pixelSize: 13; font.weight: Font.Bold }
    // For the names: the longest, bold, its line and what is said beside it. Long ones make the blocks a little smaller, never run under the pieces.
    readonly property real words: small ? Math.max(118, Math.min(stage.width * .42, layers.reduce(function(most, row) { return Math.max(most, Math.ceil(slim.advanceWidth(row.title)) + 22 + (row.note ? Math.ceil(slim.advanceWidth(row.note)) + 8 : 0)) }, 0))) : layers.reduce(function(most, row) { return Math.max(most, Math.ceil(bold.advanceWidth(row.title)) + 48) }, layers.some(function(row) { return row.note !== "" }) ? 226 : 200)
    readonly property var keys: layers.map(function(row) { return row.key })
    function side(level) { return Math.max(base - shrink * level, .92) }
    function half(level) { return side(level) * Math.SQRT2 / 2 * unit }
    readonly property var order: {
        var all = keys.slice()
        if (drag && drag.inside && !drag.has && all.indexOf(drag.key) < 0) all.splice(Math.min(drag.seat, all.length), 0, drag.key)
        return all
    }
    readonly property real tall: half(0) * tilt + half(Math.min(Math.max(order.length, 1) - 1, most)) * tilt + order.length * thick + 10
    readonly property real zoom: Math.max(.2, Math.min((width - words) / (half(0) * 2 + 10), (height - 24) / tall, 1.12))
    readonly property real middle: half(0) * zoom + Math.max(0, (width - words - half(0) * 2 * zoom) / 2)
    readonly property real ground: (height + tall * zoom) / 2 - (half(0) * tilt + thick / 2) * zoom
    readonly property real wordsAt: middle + half(0) * zoom + (small ? 4 : 16)
    function seat(level) { return ground - level * thick * zoom }
    // The rows are made anew every second of a download: the blocks are only moved when they really stand differently.
    readonly property string standing: order.join("\n")
    onLayersChanged: sync()
    onDragChanged: { sync(); wake() }
    onStandingChanged: wake()
    onZoomChanged: wake()
    onWidthChanged: wake()
    onHeightChanged: wake()
    onAtChanged: wake()
    property bool opened: false
    readonly property alias moving: motion.running

    ListModel { id: blocks }
    function find(key) { for (var i = 0; i < blocks.count; i++) if (blocks.get(i).key === key && !blocks.get(i).gone) return i; return -1 }
    function sync() {
        var wanted = {}
        layers.forEach(function(row) { wanted[row.key] = row })
        if (drag && !wanted[drag.key]) wanted[drag.key] = {key: drag.key, title: drag.title, note: "", busy: "", idle: false, lost: false}
        for (var i = 0; i < blocks.count; i++) if (!wanted[blocks.get(i).key] && !blocks.get(i).gone) blocks.setProperty(i, "gone", true)
        Object.keys(wanted).forEach(function(key, turn) {
            var row = wanted[key], found = find(key)
            if (found < 0) blocks.append({key: key, title: row.title, note: row.note || "", busy: row.busy || "", idle: row.idle === true, lost: row.lost === true, gone: false, drop: opened ? 90 : 70 + turn * 46})
            else {
                blocks.setProperty(found, "title", row.title); blocks.setProperty(found, "note", row.note || ""); blocks.setProperty(found, "busy", row.busy || ""); blocks.setProperty(found, "idle", row.idle === true)
                blocks.setProperty(found, "lost", row.lost === true)
            }
        })
        if (layers.length) opened = true
    }
    function wake() { if (visible) motion.running = true }
    onVisibleChanged: if (visible) wake()

    FrameAnimation {
        id: motion
        onTriggered: {
            var step = Math.min(.03, frameTime || .016), busy = false
            for (var i = repeater.count - 1; i >= 0; i--) { var item = repeater.itemAt(i); if (item && item.move(step)) busy = true }
            for (i = blocks.count - 1; i >= 0; i--) { item = repeater.itemAt(i); if (item && item.finished) blocks.remove(i) }
            if (!busy && !stage.drag) running = false
        }
    }

    Rectangle {      // the shadow under the lowest block
        width: 640 * stage.zoom; height: 300 * stage.zoom; radius: height / 2
        x: stage.middle - width / 2; y: stage.ground - height * .36; visible: stage.layers.length > 0
        color: "transparent"
        Repeater {
            model: theme.lite ? 24 : 10
            Rectangle {
                required property int index
                readonly property real step: theme.lite ? .029 : .07        // on a light ground the rings would show
                anchors.centerIn: parent; width: parent.width * (1 - index * step); height: parent.height * (1 - index * step)
                radius: height / 2; color: Qt.rgba(0, 0, 0, theme.lite ? .0062 : .045)
            }
        }
    }

    Repeater {
        id: repeater
        model: blocks
        Item {
            id: block
            required property string key
            required property string title
            required property string note
            required property string busy
            required property bool idle
            required property bool lost         // its file is not there any more
            required property bool gone
            required property real drop
            objectName: "accelLayer_" + key
            property real px: 0
            property real py: 0
            property real vx: 0
            property real vy: 0
            property real seen: 0
            property real wide: 0
            property int level: 0
            property string picture: ""
            property bool finished: false
            property bool placed: false
            readonly property bool chosen: key === stage.at || (!!stage.drag && stage.drag.key === key)
            readonly property bool held: !!stage.drag && stage.drag.key === key && !(stage.drag.inside && !stage.drag.has)
            property real leaveX: 0
            property real leaveY: 0
            onGoneChanged: { leaveX = px - 90; leaveY = py - 10; stage.wake() }
            onChosenChanged: stage.wake()
            anchors.fill: parent
            z: held ? 99 : level + 1

            function move(step) {
                var seat = stage.order.indexOf(key), tx = 0, ty = seat >= 0 ? stage.seat(seat) : py, shown = 1, pull = 430
                if (seat >= 0) level = seat
                if (!placed) { placed = true; if (held) { px = stage.drag.x - stage.middle; py = stage.drag.y; seen = .6 } else py = ty - drop }
                if (gone) { tx = leaveX; ty = leaveY; shown = 0 }
                else if (held) { tx = stage.drag.x - stage.middle; ty = stage.drag.y; pull = 2200; if (stage.drag.has && !stage.drag.inside) shown = .6 }
                if (stage.calm) { px = tx; py = ty; vx = vy = 0; seen = shown }
                else {
                    var brake = 2 * Math.sqrt(pull) * .84
                    for (var i = 0; i < 4; i++) { var d = step / 4; vx += ((tx - px) * pull - vx * brake) * d; vy += ((ty - py) * pull - vy * brake) * d; px += vx * d; py += vy * d }
                    seen += (shown - seen) * (1 - Math.exp(-step * (gone ? 16 : 26)))
                }
                if (gone && (seen < .03 || stage.calm)) { finished = true; return false }
                var n = Math.min(level, stage.most), want = stage.side(n)
                if (!wide) wide = want
                wide = stage.calm ? want : wide + (want - wide) * (1 - Math.exp(-step * 18))
                var above = seat >= 0 ? stage.order[seat + 1] : undefined, on = above === undefined ? null : stage.itemOf(above)
                var covered = seat >= 0 && !!on && !held && !gone && Math.abs(on.py - (py - stage.thick * stage.zoom)) < stage.thick * stage.zoom * .55
                picture = (chosen ? covered ? "bc" : "bt" : covered ? above === stage.at ? "u" : "c" : "t") + n
                return Math.abs(tx - px) + Math.abs(ty - py) > .1 || Math.abs(vx) + Math.abs(vy) > 2 || Math.abs(shown - seen) > .01 || Math.abs(want - wide) > .004
            }

            Image {
                id: face
                width: 540; height: 360; opacity: block.idle ? 0 : block.seen
                x: stage.middle + block.px - 270; y: block.py - 180
                scale: stage.zoom * (block.wide || 1) / stage.side(Math.min(block.level, stage.most))
                source: block.picture ? "../assets/accel/" + (theme.lite && block.picture[0] !== "b" ? "l" : "") + block.picture + ".webp" : ""
                smooth: true; mipmap: true
                Accessible.ignored: true
                MouseArea {
                    anchors.fill: parent
                    // Only the block itself takes the pointer: its six corners, not the square picture around it.
                    containmentMask: QtObject {
                        function contains(point: point) : bool {
                            var w = stage.half(Math.min(block.level, stage.most)), h = w * stage.tilt, x = Math.abs(point.x - 270), y = point.y - 180
                            return x <= w && Math.abs(y) <= stage.thick / 2 + h * (1 - x / w)
                        }
                    }
                    cursorShape: Qt.PointingHandCursor
                    preventStealing: true
                    onPressed: function(mouse) { dragger.press(block.key, block.title, true, this, mouse) }
                    onPositionChanged: function(mouse) { dragger.follow(this, mouse) }
                    onReleased: if (!dragger.drop()) stage.picked(block.key)
                    onCanceled: dragger.cancel()
                }
            }
            Shape {      // the same block, only its edges
                id: edges
                objectName: "accelOutline_" + block.key
                readonly property real w: (block.wide || 1) * Math.SQRT2 / 2 * stage.unit * stage.zoom
                readonly property real h: w * stage.tilt
                readonly property real t: stage.thick * stage.zoom / 2
                visible: block.idle; opacity: block.seen; x: stage.middle + block.px; y: block.py
                Accessible.ignored: true
                ShapePath {
                    strokeColor: block.chosen ? theme.accent : stage.tone.edge; strokeWidth: 1.5; fillColor: "transparent"; joinStyle: ShapePath.RoundJoin
                    PathSvg { path: "M" + -edges.w + " " + -edges.t + "L0 " + (-edges.t - edges.h) + "L" + edges.w + " " + -edges.t + "V" + edges.t + "L0 " + (edges.t + edges.h) + "L" + -edges.w + " " + edges.t + "Z"
                                  + "M" + -edges.w + " " + -edges.t + "L0 " + (-edges.t + edges.h) + "L" + edges.w + " " + -edges.t + "M0 " + (-edges.t + edges.h) + "V" + (edges.t + edges.h) }
                }
            }
            Rectangle {
                readonly property real from: stage.middle + block.px + stage.half(Math.min(block.level, stage.most)) * stage.zoom + 5
                x: from; y: Math.round(block.py); width: Math.max(0, stage.wordsAt + block.px - from); height: 1
                color: block.chosen ? theme.accent : stage.tone.wire; opacity: block.held ? 0 : block.seen * (block.chosen ? 1 : .55)
            }
            Item {
                id: tag
                objectName: "accelName_" + block.key
                x: stage.wordsAt + block.px + (stage.small ? 2 : 8); y: block.py - height / 2; opacity: block.seen
                width: Math.min(Math.max(line.implicitWidth, block.lost ? missing.implicitWidth : 0) + 24, stage.width - x); height: stage.small ? 26 : 44
                activeFocusOnTab: !block.gone
                Accessible.role: Accessible.RadioButton; Accessible.name: block.title + (block.note ? ", " + block.note : "") + (block.busy ? ", " + block.busy : "") + (block.lost ? ", " + missingWords.text : ""); Accessible.checked: block.key === stage.at
                Accessible.onPressAction: stage.picked(block.key)
                Keys.onSpacePressed: stage.picked(block.key)
                Keys.onReturnPressed: stage.picked(block.key)
                Keys.onUpPressed: stage.step(block.key, 1)
                Keys.onDownPressed: stage.step(block.key, -1)
                Keys.onDeletePressed: stage.removeAsked(block.key)
                Keys.onPressed: function(event) { if (event.key === Qt.Key_Backspace) { stage.removeAsked(block.key); event.accepted = true } }
                Rectangle { anchors.fill: parent; radius: 12; color: "transparent"; border.width: tag.activeFocus ? 2 : 0; border.color: theme.accentHover }
                Row {
                    id: line
                    x: 12; anchors.verticalCenter: parent.verticalCenter; anchors.verticalCenterOffset: !block.lost ? 0 : stage.small ? -8 : -9; spacing: stage.small ? 8 : 12
                    FText {
                        // Which of two places it is in is always read whole.
                        width: Math.min(implicitWidth, stage.width - tag.x - 12 - (beside.visible ? beside.implicitWidth + line.spacing : 0))
                        text: block.title; wrapMode: Text.NoWrap; elide: Text.ElideRight; anchors.verticalCenter: parent.verticalCenter
                        font.pixelSize: stage.small ? block.chosen ? 13 : 12 : block.chosen ? 18 : 16; font.weight: block.chosen ? Font.Bold : Font.Normal
                        color: block.chosen || hover.containsMouse ? stage.tone.bright : stage.tone.name
                    }
                    FText {
                        id: beside
                        visible: text !== ""; text: block.busy || block.note; wrapMode: Text.NoWrap; font.pixelSize: stage.small ? 12 : 13
                        anchors.verticalCenter: parent.verticalCenter; color: block.busy || block.chosen ? theme.accent : stage.tone.faint
                    }
                }
                Row {       // below the name, and both together level with the line
                    id: missing
                    objectName: "accelMissing_" + block.key
                    visible: block.lost; x: 12; anchors.verticalCenter: parent.verticalCenter; anchors.verticalCenterOffset: stage.small ? 7 : 11; spacing: 5
                    AccelGlyph { anchors.verticalCenter: parent.verticalCenter; path: "M12 4 21 20H3zM12 10v4M12 17.2v.1"; ink: theme.warning; size: 16 }
                    FText { id: missingWords; anchors.verticalCenter: parent.verticalCenter; text: t("File missing", "文件不在了"); wrapMode: Text.NoWrap; font.pixelSize: 13; color: stage.tone.quiet }
                }
                MouseArea {
                    id: hover
                    anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; preventStealing: true
                    onPressed: function(mouse) { dragger.press(block.key, block.title, true, this, mouse) }
                    onPositionChanged: function(mouse) { dragger.follow(this, mouse) }
                    onReleased: if (!dragger.drop()) stage.picked(block.key)
                    onCanceled: dragger.cancel()
                }
            }
        }
    }
    function itemOf(key) { var i = find(key); return i < 0 ? null : repeater.itemAt(i) }
    function step(key, by) { var next = keys[keys.indexOf(key) + by]; if (next === undefined) return; picked(next); var item = itemOf(next); if (item) for (var i = 0; i < item.children.length; i++) if (item.children[i].activeFocusOnTab) item.children[i].forceActiveFocus() }
}
