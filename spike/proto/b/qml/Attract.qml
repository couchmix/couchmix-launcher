// The library's always-on attract animation: three soft blobs drifting
// behind the covers. Paused (not restarted) when running goes false, so it
// picks up where it was.
import QtQuick

Item {
    id: attract
    property real u: 1
    property bool running: true
    property real phase: 0

    NumberAnimation on phase {
        from: 0
        to: Math.PI * 2
        duration: 30000
        loops: Animation.Infinite
        running: true
        paused: !attract.running
        onPausedChanged: backend.anim("attract", running && !paused)
        Component.onCompleted: backend.anim("attract", running && !paused)
    }

    Image {
        source: "../assets/blob-a.png"
        width: 1500 * attract.u
        height: width
        x: attract.width * 0.15 - width / 2 + Math.cos(attract.phase) * 260 * attract.u
        y: attract.height * 0.3 - height / 2 + Math.sin(attract.phase * 2) * 140 * attract.u
        opacity: 0.32
    }
    Image {
        source: "../assets/blob-b.png"
        width: 1300 * attract.u
        height: width
        x: attract.width * 0.8 - width / 2 + Math.sin(attract.phase + 1.3) * 300 * attract.u
        y: attract.height * 0.65 - height / 2 + Math.cos(attract.phase * 2 + 0.5) * 160 * attract.u
        opacity: 0.26
    }
    Image {
        source: "../assets/blob-c.png"
        width: 1100 * attract.u
        height: width
        x: attract.width * 0.5 - width / 2 + Math.cos(attract.phase * 3 + 2.0) * 340 * attract.u
        y: attract.height * 0.9 - height / 2 + Math.sin(attract.phase + 0.7) * 120 * attract.u
        opacity: 0.22
    }
}
