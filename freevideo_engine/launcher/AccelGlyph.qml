import QtQuick
import QtQuick.Shapes

// One line drawing on a 24 by 24 ground, in the weight the page's other signs have.
Item {
    id: glyph
    property string path: ""
    property color ink: theme.muted
    property real size: 18
    implicitWidth: size; implicitHeight: size; width: size; height: size
    // Where Qt draws without a graphics card, a shape in a list goes on past the list's edge. A painted one ends there.
    readonly property bool painted: GraphicsInfo.api === GraphicsInfo.Software
    onPathChanged: drawn.requestPaint()
    onInkChanged: drawn.requestPaint()
    Shape {
        visible: !glyph.painted
        width: glyph.size; height: glyph.size       // a shape's own size is its line's: a dash would be as low as it is thin
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeColor: glyph.ink; strokeWidth: 1.8; fillColor: "transparent"; capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
            scale: Qt.size(glyph.size / 24, glyph.size / 24)
            PathSvg { path: glyph.path }
        }
    }
    Canvas {
        id: drawn
        visible: glyph.painted
        width: glyph.size; height: glyph.size
        onWidthChanged: requestPaint()
        onPaint: {
            var ctx = getContext("2d")
            ctx.reset(); ctx.scale(width / 24, height / 24)
            ctx.strokeStyle = glyph.ink; ctx.lineWidth = 1.8 * 24 / width; ctx.lineCap = "round"; ctx.lineJoin = "round"
            ctx.path = glyph.path; ctx.stroke()
        }
    }
}
