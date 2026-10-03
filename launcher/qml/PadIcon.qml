// A gamepad, from plain shapes: body, grips, d-pad and four buttons.
import QtQuick

Item {
    id: pad
    property color color: root.cFg
    height: width * 0.6

    Rectangle {  // left grip
        x: pad.width * 0.06; y: pad.height * 0.35
        width: pad.width * 0.3; height: pad.height * 0.65
        radius: width / 2
        color: pad.color
    }
    Rectangle {  // right grip
        x: pad.width * 0.64; y: pad.height * 0.35
        width: pad.width * 0.3; height: pad.height * 0.65
        radius: width / 2
        color: pad.color
    }
    Rectangle {  // body
        width: pad.width; height: pad.height * 0.62
        radius: height / 2
        color: pad.color
    }
    Rectangle {  // d-pad, across
        x: pad.width * 0.14; y: pad.height * 0.26
        width: pad.width * 0.2; height: pad.height * 0.1
        color: root.cPanel
    }
    Rectangle {  // d-pad, down
        x: pad.width * 0.205; y: pad.height * 0.155
        width: pad.width * 0.07; height: pad.height * 0.32
        color: root.cPanel
    }
    Repeater {  // face buttons
        model: [[0.74, 0.14], [0.66, 0.27], [0.82, 0.27], [0.74, 0.40]]
        delegate: Rectangle {
            required property var modelData
            width: pad.width * 0.075; height: width; radius: width / 2
            x: pad.width * modelData[0] - width / 2
            y: pad.height * modelData[1] - height / 2 + pad.height * 0.05
            color: root.cPanel
        }
    }
}
