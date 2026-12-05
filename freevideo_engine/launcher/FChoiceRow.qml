import QtQuick
import QtQuick.Layouts

// Two choices side by side; one above the other when side by side would cut a word of either in the middle
// (a narrow window, a long word in some language).
GridLayout {
    columnSpacing: 12; rowSpacing: 12
    columns: {
        let needed = 0
        for (const child of children)
            if (child.visible && child.neededWidth !== undefined) needed = Math.max(needed, child.neededWidth)
        return width >= 2 * needed + columnSpacing ? 2 : 1
    }
}
