-- Gespeicherte Stream-Lautstärken nicht wiederherstellen: WirePlumber merkt sie pro media.role,
-- dadurch erbt jedes mpv die vom Ducking auf 0 gesetzte Lautstärke von Splash/Backgroundmusic.
-- Syntax für WirePlumber 0.4.x; ab 0.5: node.stream.restore-props = false in wireplumber.conf.d/
stream_defaults.properties["restore-props"] = false
