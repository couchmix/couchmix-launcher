import QtQuick

Fader {
    id: drop
    readonly property real u: root.u
    readonly property var info: backend.landrop || ({})
    readonly property bool activeServer: info.active === true
    readonly property bool starting: info.starting === true
    readonly property var drops: info.drops || []
    readonly property int maxVisibleDrops: 4
    readonly property var visibleDrops: drops.length > maxVisibleDrops
                                        ? drops.slice(drops.length - maxVisibleDrops) : drops
    readonly property int hiddenDropsCount: Math.max(0, drops.length - maxVisibleDrops)
    readonly property real edge: surface.contentInset

    function dropTone(t) {
        return t === "bad" ? Theme.coral : t === "ok" ? Theme.text : Theme.muted
    }

    WidePane {
        id: surface
        contentBottom: Math.max(qr.y + qr.height, details.y + details.height)
    }

    PaneHeading {
        pane: surface
        objectName: "lanDropHeading"
        text: "Send a game file"
    }

    Text {
        x: drop.edge
        y: 222 * drop.u
        width: drop.width - 2 * drop.edge
        elide: Text.ElideRight
        textFormat: Text.PlainText
        text: "Connect your phone or PC to the same network as your console."
        color: Theme.muted
        font.family: Theme.sans
        font.weight: Theme.medium
        font.pixelSize: 28 * drop.u
    }

    QrCode {
        id: qr
        objectName: "lanDropQr"
        x: drop.edge
        y: 288 * drop.u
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
                  : (drop.info.error || "") !== "" ? drop.info.error
                  : "Receiver paused.\nPress A to restart."
            color: (drop.info.error || "") !== "" ? Theme.coral : Theme.muted
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 28 * drop.u
        }
    }

    Column {
        id: details
        objectName: "lanDropDetails"
        x: drop.edge + 480 * drop.u
        y: 288 * drop.u
        width: drop.width - x - drop.edge
        spacing: 14 * drop.u

        Text {
            objectName: "lanDropState"
            width: parent.width
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: drop.starting ? "Starting local companion..."
                  : (drop.info.error || "") !== "" ? drop.info.error
                  : drop.activeServer
                    ? "Scan the QR code with your phone or open this address in any browser on your network."
                    : "LAN Drop paused after inactivity. Press A to restart."
            color: (drop.info.error || "") !== "" ? Theme.coral
                   : Theme.text
            font.family: Theme.sans
            font.weight: Theme.semibold
            font.pixelSize: 30 * drop.u
        }

        Text {
            visible: (drop.info.url || "") !== ""
            objectName: "lanDropUrl"
            width: parent.width
            maximumLineCount: 2
            wrapMode: Text.WrapAnywhere
            elide: Text.ElideRight
            textFormat: Text.PlainText
            text: drop.info.url || ""
            color: Theme.accent
            font.family: Theme.sans
            font.weight: Theme.bold
            font.pixelSize: 30 * drop.u
        }

        Column {
            visible: drop.drops.length > 0
            objectName: "lanDropList"
            width: parent.width
            spacing: 8 * drop.u

            Text {
                textFormat: Text.PlainText
                text: "Received files:"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 22 * drop.u
            }

            Repeater {
                model: drop.visibleDrops
                delegate: Rectangle {
                    required property var modelData
                    objectName: "lanDropRow"
                    width: parent.width
                    height: 46 * drop.u
                    radius: 12 * drop.u
                    color: Theme.raised

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 18 * drop.u
                        anchors.right: dropMeta.left
                        anchors.rightMargin: 14 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: modelData.title || modelData.filename || ""
                        color: Theme.text
                        font.family: Theme.sans
                        font.weight: Theme.semibold
                        font.pixelSize: 24 * drop.u
                    }

                    Row {
                        id: dropMeta
                        anchors.right: parent.right
                        anchors.rightMargin: 18 * drop.u
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 10 * drop.u

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(implicitWidth, 420 * drop.u)
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                            text: modelData.status || ""
                            color: drop.dropTone(modelData.tone)
                            font.family: Theme.sans
                            font.weight: Theme.semibold
                            font.pixelSize: 22 * drop.u
                        }
                    }
                }
            }

            Text {
                objectName: "lanDropMoreDrops"
                visible: drop.hiddenDropsCount > 0
                textFormat: Text.PlainText
                text: "+" + drop.hiddenDropsCount + " more"
                color: Theme.muted
                font.family: Theme.sans
                font.weight: Theme.semibold
                font.pixelSize: 21 * drop.u
            }
        }
    }
}
