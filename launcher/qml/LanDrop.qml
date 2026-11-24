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
    readonly property var presentFiles: info.present_files || []
    readonly property var missingFiles: info.missing_files || []
    readonly property bool allFilesReceived: info.all_files_received === true
    readonly property var drops: info.drops || []
    readonly property real edge: surface.contentInset

    function dropTone(t) {
        return t === "bad" ? Theme.coral : t === "sky" ? Theme.sky : t === "ok" ? Theme.text : Theme.muted
    }

    function isFilePresent(name) {
        if (presentFiles.indexOf(name) >= 0)
            return true
        if (missingFiles.length > 0)
            return missingFiles.indexOf(name) < 0
        return allFilesReceived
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
                  : drop.allFilesReceived
                    ? "All required game files received! Press Back to play."
                  : drop.activeServer
                    ? (drop.targeted
                       ? "Scan the QR code to upload the required game files from your phone or computer."
                       : "Scan the QR code with your phone or open this address in any browser on your network.")
                    : "LAN Drop is not running."
            color: (drop.info.error || "") !== "" ? Theme.coral
                   : drop.allFilesReceived ? Theme.accent
                   : Theme.text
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
            objectName: "lanDropRequiredList"
            width: parent.width
            spacing: 8 * drop.u

            Text {
                objectName: "lanDropRequiredHeading"
                textFormat: Text.PlainText
                text: drop.allFilesReceived
                      ? ("All required files received (" + drop.requiredFiles.length + "/" + drop.requiredFiles.length + "):")
                      : (drop.missingFiles.length > 0
                         ? ("Required files (" + drop.missingFiles.length + " remaining):")
                         : "Required files:")
                color: drop.allFilesReceived ? Theme.accent : Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 24 * drop.u
            }

            Repeater {
                model: drop.requiredFiles
                delegate: Rectangle {
                    required property string modelData
                    readonly property bool received: drop.isFilePresent(modelData)
                    width: parent.width
                    height: 44 * drop.u
                    radius: 12 * drop.u
                    color: Theme.raised
                    Text {
                        x: 18 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 170 * drop.u
                        elide: Text.ElideMiddle
                        textFormat: Text.PlainText
                        text: (parent.received ? "✓  " : "•  ") + modelData
                        color: parent.received ? Theme.muted : Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.medium
                        font.pixelSize: 24 * drop.u
                    }
                    Text {
                        anchors.right: parent.right
                        anchors.rightMargin: 18 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: parent.received ? "Received" : "Needed"
                        color: parent.received ? Theme.accent : Theme.sky
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 22 * drop.u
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
                        anchors.left: parent.left
                        anchors.leftMargin: 20 * drop.u
                        anchors.right: dropMeta.left
                        anchors.rightMargin: 16 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: modelData.title || modelData.filename || ""
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 26 * drop.u
                    }

                    Row {
                        id: dropMeta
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
                            width: Math.min(implicitWidth, 460 * drop.u)
                            elide: Text.ElideRight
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
