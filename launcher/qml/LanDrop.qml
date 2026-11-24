// QR LAN Drop: drag-and-drop games or PortMaster BYOD game files from a phone or PC.
import QtQuick

Fader {
    id: drop
    readonly property real u: root.u
    readonly property var info: backend.landrop || ({})
    readonly property bool activeServer: info.active === true
    readonly property bool starting: info.starting === true
    readonly property bool targeted: (info.target_game_id || "") !== ""
    readonly property var requiredFiles: info.required_files || []
    readonly property var drops: info.drops || []
    readonly property real edge: surface.contentInset

    function dropTone(t) {
        return t === "bad" ? Theme.coral : t === "sky" ? Theme.sky : t === "ok" ? Theme.text : Theme.muted
    }

    WidePane {
        id: surface
        contentBottom: Math.max(qr.y + qr.height, details.y + details.height)
    }

    PaneHeading {
        pane: surface
        text: drop.targeted ? "Drop game files" : "Drop from Phone / PC"
    }

    Text {
        x: drop.edge
        y: 226 * drop.u
        width: drop.width - 2 * drop.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: drop.targeted
              ? ("For: " + (drop.info.target_name || drop.info.target_game_id))
              : "Send ROMs, .cmx cartridges, .tic, .love, .pck, .swf, or HTML5 .zip files over local Wi-Fi."
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * drop.u
    }

    QrCode {
        id: qr
        objectName: "lanDropQr"
        x: drop.edge
        y: 300 * drop.u
        width: 420 * drop.u
        height: 420 * drop.u
        qrData: drop.info.qr || ({})
    }

    Rectangle {
        visible: !qr.visible
        x: qr.x
        y: qr.y
        width: qr.width
        height: qr.height
        radius: 18 * drop.u
        color: Theme.raised
        Text {
            anchors.centerIn: parent
            width: parent.width - 48 * drop.u
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: drop.starting ? "Starting local receiver..."
                  : (drop.info.error || "Receiver is offline.")
            color: (drop.info.error || "") !== "" ? Theme.coral : Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * drop.u
        }
    }

    Column {
        id: details
        x: drop.edge + 480 * drop.u
        y: 300 * drop.u
        width: drop.width - x - drop.edge
        spacing: 20 * drop.u

        Text {
            objectName: "lanDropState"
            width: parent.width
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            text: drop.starting ? "Starting LAN Drop server..."
                  : (drop.info.error || "") !== "" ? drop.info.error
                  : drop.activeServer
                    ? (drop.targeted
                       ? "Scan the QR code to upload the required game files from your phone or computer."
                       : "Scan the QR code with your phone or open this address in any browser on your network.")
                    : "LAN Drop is not running."
            color: (drop.info.error || "") !== "" ? Theme.coral : Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 32 * drop.u
        }

        Text {
            visible: (drop.info.url || "") !== ""
            objectName: "lanDropUrl"
            width: parent.width
            wrapMode: Text.WrapAnywhere
            textFormat: Text.PlainText
            text: drop.info.url || ""
            color: Theme.accent
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 34 * drop.u
        }

        Text {
            visible: drop.targeted && (drop.info.byod_instructions || "") !== ""
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 3
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: drop.info.byod_instructions || ""
            color: Theme.text
            font.family: Theme.sans
            font.weight: Theme.medium
            font.pixelSize: 26 * drop.u
        }

        Column {
            visible: drop.targeted && drop.requiredFiles.length > 0
            width: parent.width
            spacing: 8 * drop.u

            Text {
                textFormat: Text.PlainText
                text: "Required files:"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * drop.u
            }

            Repeater {
                model: drop.requiredFiles
                delegate: Rectangle {
                    required property string modelData
                    width: parent.width
                    height: 44 * drop.u
                    radius: 12 * drop.u
                    color: Theme.raised
                    Text {
                        x: 18 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 36 * drop.u
                        elide: Text.ElideMiddle
                        textFormat: Text.PlainText
                        text: "•  " + modelData
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 24 * drop.u
                    }
                }
            }
        }

        Column {
            visible: drop.drops.length > 0
            objectName: "lanDropList"
            width: parent.width
            spacing: 10 * drop.u

            Text {
                textFormat: Text.PlainText
                text: "Received files:"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * drop.u
            }

            Repeater {
                model: drop.drops
                delegate: Rectangle {
                    required property var modelData
                    width: parent.width
                    height: 60 * drop.u
                    radius: 14 * drop.u
                    color: Theme.raised

                    Text {
                        x: 20 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 280 * drop.u
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: modelData.title || modelData.filename || ""
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 26 * drop.u
                    }

                    Row {
                        anchors.right: parent.right
                        anchors.rightMargin: 20 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 12 * drop.u

                        Rectangle {
                            visible: (modelData.badge || "") !== ""
                            height: 34 * drop.u
                            width: badgeLabel.implicitWidth + 22 * drop.u
                            radius: 17 * drop.u
                            color: Theme.ground
                            Text {
                                id: badgeLabel
                                anchors.centerIn: parent
                                textFormat: Text.PlainText
                                text: modelData.badge || ""
                                color: Theme.muted
                                font.family: Theme.sans
                                font.weight: Theme.semibold
                                font.pixelSize: 20 * drop.u
                            }
                        }

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            textFormat: Text.PlainText
                            text: modelData.status || ""
                            color: drop.dropTone(modelData.tone)
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 24 * drop.u
                        }
                    }
                }
            }
        }
    }
}
