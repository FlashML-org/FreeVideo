import QtQuick
import QtQuick.Layouts

// Two choices side by side while both read well at half the width (FChoice.fitsInPair: each title on one line, no word
// cut, no line of one or two words at the end); otherwise one above the other.
// `across`: how many side by side when they fit (three for the Models page's install methods).
GridLayout {
    readonly property bool pairRow: true
    property int across: 2
    columnSpacing: 12; rowSpacing: 12
    columns: {
        for (const child of children)
            if (child.visible && child.fitsInPair === false) return 1
        return across
    }
}
