import QtQuick

Canvas {
    property string kind: "folder"
    property color ink: theme.accent
    property color knockout: theme.bg
    property real weight: 1.6
    onWeightChanged: requestPaint()
    implicitWidth: 24; implicitHeight: 24
    onKindChanged: requestPaint()
    onInkChanged: requestPaint()
    onKnockoutChanged: requestPaint()
    onPaint: {
        var c = getContext("2d"); c.reset(); c.scale(width/24, height/24)
        c.strokeStyle = ink; c.lineWidth = weight; c.lineCap = "round"; c.lineJoin = "round"; c.beginPath()
        if (kind === "folder") { c.moveTo(3,7); c.lineTo(3,19); c.lineTo(21,19); c.lineTo(21,7); c.lineTo(12,7); c.lineTo(10,4); c.lineTo(3,4); c.closePath() }
        else if (kind === "search") { c.moveTo(17,10.5); c.arc(10.5,10.5,6.5,0,Math.PI*2); c.moveTo(15.2,15.2); c.lineTo(20.5,20.5) }
        else if (kind === "check") { c.moveTo(5,12.5); c.lineTo(10,17.5); c.lineTo(19.5,7) }
        else if (kind === "chevron-down") { c.moveTo(5,9); c.lineTo(12,16); c.lineTo(19,9) }
        else if (kind === "warning") { c.moveTo(12,3.5); c.lineTo(21.5,20); c.lineTo(2.5,20); c.closePath(); c.moveTo(12,9.5); c.lineTo(12,14.5); c.moveTo(12,17.2); c.lineTo(12,17.3) }
        else if (kind === "info") { c.arc(12,12,9.5,0,Math.PI*2); c.moveTo(12,11); c.lineTo(12,16.5); c.moveTo(12,7.6); c.lineTo(12,7.7) }
        else if (kind === "play") { c.moveTo(8,4); c.lineTo(20,12); c.lineTo(8,20); c.closePath() }
        else if (kind === "terminal") { c.rect(2,4,20,16); c.moveTo(6,9); c.lineTo(9,12); c.lineTo(6,15); c.moveTo(12,15); c.lineTo(17,15) }
        else if (kind === "download") { c.moveTo(12,3); c.lineTo(12,15); c.moveTo(7,10); c.lineTo(12,15); c.lineTo(17,10); c.moveTo(4,16); c.lineTo(4,21); c.lineTo(20,21); c.lineTo(20,16) }
        else if (kind === "settings") { c.moveTo(5,3); c.lineTo(5,21); c.moveTo(12,3); c.lineTo(12,21); c.moveTo(19,3); c.lineTo(19,21); c.stroke(); c.beginPath(); c.fillStyle=knockout; c.rect(2,7,6,4); c.rect(9,14,6,4); c.rect(16,6,6,4); c.fill() }
        else if (kind === "text") { c.moveTo(5,5); c.lineTo(19,5); c.moveTo(12,5); c.lineTo(12,20); c.moveTo(8,20); c.lineTo(16,20) }
        else if (kind === "disk") { c.rect(3,7,18,10); c.moveTo(3,13); c.lineTo(21,13); c.moveTo(16.5,15.2); c.lineTo(17.5,15.2) }
        else if (kind === "decoder") { c.rect(3,5,18,14); c.moveTo(8,9); c.lineTo(5,12); c.lineTo(8,15); c.moveTo(16,9); c.lineTo(19,12); c.lineTo(16,15) }
        else if (kind === "image") { c.rect(4,4,16,16); c.moveTo(4,17); c.lineTo(9.5,11.5); c.lineTo(14,16); c.lineTo(16,14); c.lineTo(20,18); c.moveTo(16.4,8.6); c.arc(15,8.6,1.4,0,Math.PI*2) }
        else if (kind === "cube") { c.moveTo(12,3); c.lineTo(20,7.5); c.lineTo(20,16.5); c.lineTo(12,21); c.lineTo(4,16.5); c.lineTo(4,7.5); c.closePath(); c.moveTo(4,7.5); c.lineTo(12,12); c.lineTo(20,7.5); c.moveTo(12,12); c.lineTo(12,21) }
        else if (kind === "spark") { c.moveTo(12,3); c.lineTo(13.8,10.2); c.lineTo(21,12); c.lineTo(13.8,13.8); c.lineTo(12,21); c.lineTo(10.2,13.8); c.lineTo(3,12); c.lineTo(10.2,10.2); c.closePath() }
        else if (kind === "trash") { c.moveTo(4,7); c.lineTo(20,7); c.moveTo(9,7); c.lineTo(9,4); c.lineTo(15,4); c.lineTo(15,7); c.moveTo(6,7); c.lineTo(7,20); c.lineTo(17,20); c.lineTo(18,7) }
        else if (kind === "bolt") { c.moveTo(13,3); c.lineTo(5,14); c.lineTo(11,14); c.lineTo(10,21); c.lineTo(18,10); c.lineTo(12,10); c.closePath() }
        else if (kind === "stop") { c.rect(7,7,10,10) }
        else if (kind === "eye" || kind === "eyeoff") { c.moveTo(2,12); c.quadraticCurveTo(12,3,22,12); c.quadraticCurveTo(12,21,2,12); c.moveTo(15,12); c.arc(12,12,3,0,Math.PI*2); if (kind === "eyeoff") { c.moveTo(4,4); c.lineTo(20,20) } }
        else { c.rect(3,4,18,16); c.moveTo(9,8); c.lineTo(16,12); c.lineTo(9,16); c.closePath() }
        c.stroke()
    }
}
