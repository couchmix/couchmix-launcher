// A Wi-Fi network's password (milestone 018), built as Add a game is: the
// network's name as the heading and a line on what to do, the field, one
// line under it (what went wrong), then the keyboard (osk.PASSWORD: every
// key a US keyboard has, Shift giving each its other character). What's
// typed shows as dots until the Show key; Join is in the accent. The
// focus is the ring with its gap of ground, moving in 150 ms. In the
// first-time setup the top bar says the step.
import QtQuick

Fader {
    id: pw

    readonly property real u: root.u
    readonly property real edge: 120 * u
    readonly property real gap: 12 * u
    readonly property real colW: (width - 2 * edge - 11 * gap) / 12
    readonly property real keyH: 72 * u
    readonly property var info: backend.wifipass
    readonly property bool shift: info.shift === true

    function toneColor(t) {
        return t === "busy" ? Theme.sky : t === "bad" ? Theme.coral : t === "dim" ? Theme.muted : Theme.text
    }

    RoomGlass {
        x: pw.edge - padding
        y: heading.y - padding
        width: pw.width - 2 * x
        height: keys.y + keys.height + padding - y
    }

    Text {
        id: heading
        objectName: "passTitle"
        x: pw.edge
        y: 160 * pw.u
        width: pw.width - 2 * pw.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: pw.info.title || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.bold
        font.pixelSize: 48 * pw.u
        font.letterSpacing: -0.48 * pw.u
    }
    Text {
        x: pw.edge
        y: 222 * pw.u
        textFormat: Text.PlainText
        text: pw.info.line || ""
        color: Theme.text
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * pw.u
    }

    Rectangle {
        id: field
        objectName: "passField"
        x: pw.edge
        y: 276 * pw.u
        width: pw.width - 2 * pw.edge
        height: 96 * pw.u
        radius: 18 * pw.u
        color: Theme.raised

        TextMetrics {
            id: before
            font: fieldText.font
            text: pw.info.before !== undefined ? pw.info.before : (pw.info.text || "").substring(0, pw.info.cursor || 0)
        }
        Item {
            id: inside
            anchors.fill: parent
            anchors.leftMargin: 31 * pw.u
            anchors.rightMargin: 31 * pw.u
            clip: true
            readonly property real shift: Math.max(0, before.advanceWidth - width + 8 * pw.u)
            Text {
                id: fieldText
                objectName: "passText"
                x: -inside.shift
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
                text: pw.info.text || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 36 * pw.u
            }
            Rectangle {
                objectName: "caret"
                x: before.advanceWidth - inside.shift
                anchors.verticalCenter: parent.verticalCenter
                width: 3 * pw.u
                height: 48 * pw.u
                color: Theme.text
            }
        }
    }

    // One line under the field: what went wrong, or that Shift is on.
    Item {
        id: note
        objectName: "passNote"
        readonly property bool bad: pw.info.tone === "bad"
        x: pw.edge
        y: 388 * pw.u
        width: pw.width - 2 * pw.edge
        height: 34 * pw.u
        visible: (pw.info.note || "") !== ""

        Icon {
            visible: note.bad
            anchors.verticalCenter: parent.verticalCenter
            width: 28 * pw.u
            height: width
            path: note.bad ? Theme.icons.bad : ""
            color: Theme.coral
            stroke: 2.4
        }
        Text {
            x: note.bad ? 40 * pw.u : 0
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - x
            textFormat: Text.PlainText
            text: pw.info.note || ""
            color: pw.toneColor(pw.info.tone)
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * pw.u
            elide: Text.ElideRight
        }
    }

    Item {
        id: keys
        objectName: "passKeys"
        x: pw.edge
        y: 446 * pw.u
        width: pw.width - 2 * pw.edge
        height: 5 * pw.keyH + 4 * pw.gap

        Repeater {
            model: backend.passLayout
            delegate: Rectangle {
                required property var modelData
                readonly property bool done: modelData.action === "done"
                readonly property bool lit: (modelData.action === "shift" && pw.shift)
                                            || (modelData.action === "show" && pw.info.hidden === false)
                readonly property bool word: modelData.label.length > 1
                objectName: "key"
                x: modelData.col * (pw.colW + pw.gap)
                y: modelData.row * (pw.keyH + pw.gap)
                width: modelData.span * pw.colW + (modelData.span - 1) * pw.gap
                height: pw.keyH
                radius: 14 * pw.u
                color: done ? Theme.accent : lit ? Theme.text : Theme.raised
                Text {
                    anchors.centerIn: parent
                    width: parent.width - 16 * pw.u
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: parent.modelData.action === "show" ? (pw.info.show || "Show")
                          : pw.shift ? parent.modelData.upper : parent.modelData.label
                    color: parent.done ? Theme.onAccent : parent.lit ? Theme.ground : Theme.text
                    font.family: Theme.sans
                    font.weight: parent.done ? Theme.bold : Theme.semibold
                    font.pixelSize: (parent.word ? 28 : 34) * pw.u
                }
            }
        }
    }

    // The focus: the accent ring and, inside it, 5 px of ground over the
    // edge of the focused key (or the field), moving to the next one.
    Item {
        id: ring
        objectName: "passFocus"
        readonly property bool onField: (pw.info.row === undefined ? -1 : pw.info.row) < 0
        readonly property int row: pw.info.row || 0
        readonly property int col: pw.info.col || 0
        readonly property int span: pw.info.span || 1
        readonly property bool animate: pw.active && root.live
        readonly property real r: onField ? field.radius : 14 * pw.u
        x: onField ? field.x : keys.x + col * (pw.colW + pw.gap)
        y: onField ? field.y : keys.y + row * (pw.keyH + pw.gap)
        width: onField ? field.width : span * pw.colW + (span - 1) * pw.gap
        height: onField ? field.height : pw.keyH
        Behavior on x { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on y { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic; onRunningChanged: backend.anim("focus", running) } }
        Behavior on width { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }
        Behavior on height { enabled: ring.animate; NumberAnimation { duration: Theme.quick; easing.type: Easing.OutCubic } }

        Rectangle {
            x: -6 * pw.u
            y: x
            width: parent.width + 12 * pw.u
            height: parent.height + 12 * pw.u
            radius: ring.r + 6 * pw.u
            color: "transparent"
            border.width: 6 * pw.u
            border.color: Theme.ring
        }
        Rectangle {
            anchors.fill: parent
            radius: ring.r
            color: "transparent"
            border.width: 5 * pw.u
            border.color: Theme.ground
        }
    }
}
