import QtQuick

// Sits over a thumbnail you have already watched, in the style of an 8-bit "boss is here" screen: hard-edged bands of colour
// that scroll and flash, a black bar across the middle, and the channel's name typed out letter by letter above a blinking
// WATCHED. It lets clicks through and only animates while the window is in front.
Item {
    id: ov
    property string name: ""                         // typed out like a boss's name
    clip: true
    readonly property bool going: visible && Qt.application.state === Qt.ApplicationActive
    property bool flip: false                        // swaps the two colours of the bands every beat
    property bool blink: true
    property int typed: 0
    property int hold: 0
    readonly property string full: (name !== "" ? name : "WATCHED").toUpperCase().substring(0, 22)
    readonly property real band: Math.max(10, ov.height / 9)
    readonly property color colA: flip ? "#d82800" : "#0058f8"       // the classic red and blue, swapping
    readonly property color colB: flip ? "#0058f8" : "#d82800"

    Timer { interval: 110; repeat: true; running: ov.going; onTriggered: ov.flip = !ov.flip }
    Timer { interval: 330; repeat: true; running: ov.going; onTriggered: ov.blink = !ov.blink }
    Timer {                                          // type one letter every beat, hold, then start again
        interval: 75; repeat: true; running: ov.going
        onTriggered: {
            if (ov.typed < ov.full.length) ov.typed++
            else if (ov.hold++ > 22) { ov.hold = 0; ov.typed = 0 }
        }
    }

    // bands scrolling downward, hard edges, no smoothing
    Item {
        anchors.fill: parent
        property real shift: 0
        NumberAnimation on shift { from: 0; to: ov.band * 2; duration: 420; loops: Animation.Infinite; running: ov.going }
        Repeater {
            model: 14
            Rectangle {
                required property int index
                width: ov.width
                height: ov.band
                y: index * ov.band - ov.band * 2 + parent.shift
                color: index % 2 === 0 ? ov.colA : ov.colB
                antialiasing: false
            }
        }
    }

    // the black bar with the name
    Rectangle {
        anchors.verticalCenter: parent.verticalCenter
        width: parent.width
        height: Math.min(parent.height * 0.62, label.implicitHeight + ready.implicitHeight + 28)
        color: "black"
        Rectangle { anchors { left: parent.left; right: parent.right; top: parent.top } height: 3; color: "white" }
        Rectangle { anchors { left: parent.left; right: parent.right; bottom: parent.bottom } height: 3; color: "white" }
        Column {
            anchors.centerIn: parent
            spacing: 6
            Text {
                id: label
                anchors.horizontalCenter: parent.horizontalCenter
                text: ov.full.substring(0, ov.typed) + (ov.typed < ov.full.length && ov.blink ? "_" : "")
                font.family: "monospace"
                font.bold: true
                font.pixelSize: Math.max(11, Math.min(ov.width * 0.075, ov.width * 1.5 / Math.max(8, ov.full.length)))
                color: "white"
                renderType: Text.NativeRendering
            }
            Text {
                id: ready
                anchors.horizontalCenter: parent.horizontalCenter
                text: "WATCHED!"
                visible: ov.blink || ov.typed < ov.full.length
                font.family: "monospace"
                font.bold: true
                font.pixelSize: Math.max(10, ov.width * 0.07)
                color: "#fcd800"
                renderType: Text.NativeRendering
            }
        }
    }
}
