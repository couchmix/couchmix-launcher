// Developer mode (milestone 020), laid out as the pairing screen: centred,
// 960 px wide, the title and a line under it, then what it is now. The
// code is the screen's own: its six digits big on a raised panel, the
// command that sends a key with it under them; a key that came with it,
// its fingerprint whole, for Add key. Otherwise a row saying how
// something went (the pairing screen's spinner while it turns on or off,
// a tick for a key added, the mark for a code run out), and what's on, as
// Settings' rows: a label, and what it is at the right. Then a note, and
// the buttons side by side as a dialog's, the focused one enlarged. It
// moves up to fit, the buttons ending 32 px clear of the hints.
import QtQuick

Fader {
    id: dev

    readonly property real u: root.u
    readonly property var info: backend.devmode
    readonly property var rows: info.rows || []
    readonly property var buttons: info.buttons || []
    readonly property var status: info.status || ({})
    readonly property bool hasStatus: (status.text || "") !== ""
    readonly property bool hasCode: (info.code || "") !== ""
    readonly property var key: info.key || ({})
    readonly property bool hasKey: (key.fingerprint || "") !== ""
    readonly property bool turning: status.icon === "busy" && dev.active && root.live
    readonly property string track: "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16z"
    readonly property string arcPath: "M12 4a8 8 0 0 1 8 8"

    // On a raised panel: muted, and coral as fitted against it.
    function ink(tone) {
        return tone === "coral" || tone === "bad" ? Theme.coralOnPanel : tone === "muted" ? Theme.muted : Theme.text
    }

    RoomGlass {
        anchors.fill: page
        anchors.margins: -padding
    }

    Column {
        id: page
        objectName: "devPage"
        x: (dev.width - width) / 2
        y: Math.min(200 * dev.u, dev.height - (48 + 56 + 32) * dev.u - height)
        width: 960 * dev.u

        Item {
            width: parent.width
            height: 70.4 * dev.u
            Text {
                objectName: "devTitle"
                anchors.centerIn: parent
                textFormat: Text.PlainText
                text: dev.info.title || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 64 * dev.u
                font.letterSpacing: -0.64 * dev.u
            }
        }

        Item { width: 1; height: 24 * dev.u; visible: line.text !== "" }

        // 32 px, lines 1.4 high, balanced, no wider than 820 px.
        Item {
            visible: line.text !== ""
            width: parent.width
            height: line.lineCount * 44.8 * dev.u
            FontMetrics {
                id: fm
                font: line.font
            }
            Text {
                id: line
                objectName: "devLine"
                anchors.horizontalCenter: parent.horizontalCenter
                y: (44.8 * dev.u - fm.height) / 2
                width: Theme.balanced(text, 820 * dev.u, fm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                lineHeightMode: Text.FixedHeight
                lineHeight: 44.8 * dev.u
                textFormat: Text.PlainText
                text: dev.info.line || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 32 * dev.u
            }
        }

        Item { width: 1; height: 48 * dev.u }

        // The code: what's typed on the computer, so it's the biggest thing here.
        Rectangle {
            objectName: "devCode"
            visible: dev.hasCode
            width: parent.width
            height: 236 * dev.u
            radius: 24 * dev.u
            color: Theme.raised
            Text {
                objectName: "devCodeDigits"
                anchors.horizontalCenter: parent.horizontalCenter
                y: 28 * dev.u
                textFormat: Text.PlainText
                text: dev.info.code || ""
                color: Theme.text
                font.family: Theme.sans
                font.weight: Theme.bold
                font.pixelSize: 120 * dev.u
                font.letterSpacing: 10 * dev.u
            }
            Text {
                objectName: "devCommand"
                anchors.horizontalCenter: parent.horizontalCenter
                y: 172 * dev.u
                textFormat: Text.PlainText
                text: dev.info.command || ""
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 30 * dev.u
            }
        }

        // A key that came with the code, to compare with what couchmix-dev
        // printed before it's added: its name, then its whole fingerprint,
        // wrapped anywhere rather than cut, and where it came from.
        Rectangle {
            objectName: "devKey"
            visible: dev.hasKey
            width: parent.width
            height: keyWords.height + 56 * dev.u
            radius: 24 * dev.u
            color: Theme.raised
            Column {
                id: keyWords
                x: 40 * dev.u
                y: 28 * dev.u
                width: parent.width - 80 * dev.u
                spacing: 10 * dev.u
                Text {
                    objectName: "devKeyComment"
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    text: dev.key.comment || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * dev.u
                }
                Text {
                    objectName: "devKeyFingerprint"
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WrapAnywhere
                    textFormat: Text.PlainText
                    text: dev.key.fingerprint || ""
                    color: Theme.text
                    font.family: Theme.sans
                    font.weight: Theme.bold
                    font.pixelSize: 40 * dev.u
                    lineHeight: 1.15
                }
                Text {
                    objectName: "devKeyPeer"
                    visible: text !== ""
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    textFormat: Text.PlainText
                    text: dev.key.peer || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 26 * dev.u
                }
            }
        }

        // How something went: on its way, done, or not.
        Rectangle {
            objectName: "devStatus"
            visible: dev.hasStatus
            width: parent.width
            height: Math.max(104 * dev.u, words.height + 40 * dev.u)
            radius: 24 * dev.u
            color: Theme.raised

            Item {
                id: mark
                x: 32 * dev.u
                anchors.verticalCenter: parent.verticalCenter
                width: 44 * dev.u
                height: width
                Icon {
                    anchors.fill: parent
                    visible: dev.status.icon === "busy"
                    path: dev.track
                    color: Theme.raised2
                    stroke: 2.2
                }
                Icon {
                    anchors.fill: parent
                    visible: dev.status.icon === "busy"
                    path: dev.arcPath
                    color: Theme.muted
                    stroke: 2.2
                    RotationAnimator on rotation {
                        running: dev.turning
                        from: 0
                        to: 360
                        duration: 1400
                        loops: Animation.Infinite
                        onRunningChanged: backend.anim("devmode", running)
                    }
                }
                Icon {
                    anchors.fill: parent
                    visible: dev.status.icon === "check" || dev.status.icon === "bad"
                    path: dev.status.icon === "bad" ? Theme.icons.bad : Theme.icons.check
                    color: dev.status.icon === "bad" ? Theme.coralOnPanel : Theme.text
                    stroke: 2
                }
            }
            Column {
                id: words
                x: mark.x + mark.width + 20 * dev.u
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - x - 32 * dev.u
                Text {
                    objectName: "devStatusText"
                    width: parent.width
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    text: dev.status.text || ""
                    color: dev.ink(dev.status.tone === "busy" ? "muted" : dev.status.tone)
                    font.family: Theme.sans
                    font.weight: Theme.semibold
                    font.pixelSize: 30 * dev.u
                    lineHeight: 1.2
                }
                Text {
                    visible: text !== ""
                    width: parent.width
                    elide: Text.ElideMiddle
                    textFormat: Text.PlainText
                    text: dev.status.detail || ""
                    color: Theme.muted
                    font.family: Theme.sans
                    font.weight: Theme.medium
                    font.pixelSize: 26 * dev.u
                }
            }
        }

        Item { width: 1; height: 24 * dev.u; visible: dev.hasStatus && dev.rows.length > 0 }

        // What's on, as Settings' rows: 72 px, 2 px of ground between them.
        Item {
            objectName: "devRows"
            visible: dev.rows.length > 0
            width: parent.width
            height: list.height
            Rectangle {
                anchors.fill: parent
                radius: 20 * dev.u
                color: Theme.raised
            }
            Column {
                id: list
                width: parent.width
                spacing: 2 * dev.u
                Repeater {
                    model: dev.rows
                    delegate: Item {
                        required property int index
                        required property var modelData
                        width: list.width
                        height: 72 * dev.u
                        Rectangle {
                            visible: parent.index > 0
                            y: -2 * dev.u
                            width: parent.width
                            height: 2 * dev.u
                            color: Theme.ground
                        }
                        Text {
                            id: label
                            x: 32 * dev.u
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: parent.modelData.label
                            color: Theme.text
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 30 * dev.u
                        }
                        Text {
                            objectName: "devRowDetail"
                            anchors.right: parent.right
                            anchors.rightMargin: 32 * dev.u
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, parent.width - label.width - 96 * dev.u)
                            horizontalAlignment: Text.AlignRight
                            elide: Text.ElideMiddle
                            textFormat: Text.PlainText
                            text: parent.modelData.detail
                            color: dev.ink(parent.modelData.tone)
                            font.family: Theme.sans
                            font.weight: Theme.medium
                            font.pixelSize: 28 * dev.u
                        }
                    }
                }
            }
        }

        Item { width: 1; height: 24 * dev.u; visible: note.text !== "" }

        // 28 px, balanced as the line is.
        Item {
            visible: note.text !== ""
            width: parent.width
            height: note.height
            FontMetrics {
                id: noteFm
                font: note.font
            }
            Text {
                id: note
                objectName: "devNote"
                anchors.horizontalCenter: parent.horizontalCenter
                width: Theme.balanced(text, parent.width, noteFm)
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: dev.info.note || ""
                color: dev.info.tone === "bad" ? Theme.coral : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.medium
                font.pixelSize: 28 * dev.u
                lineHeight: 1.2
            }
        }

        Item { width: 1; height: 56 * dev.u; visible: dev.buttons.length > 0 }

        Row {
            visible: dev.buttons.length > 0
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 24 * dev.u
            Repeater {
                model: dev.buttons
                delegate: Ringed {
                    required property int index
                    required property var modelData
                    objectName: "devButton"
                    width: 380 * dev.u
                    height: 84 * dev.u
                    focused: index === dev.info.focus
                    fill: focused ? Theme.focusTint : Theme.raised
                    Text {
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: parent.modelData
                        color: parent.labelColor
                        font.family: Theme.sans
                        font.weight: Theme.bold
                        font.pixelSize: 32 * dev.u
                    }
                }
            }
        }
    }
}
