# USB protocol

The iPhone app listens on `127.0.0.1:7799` (device side). The laptop reaches it through Apple's
usbmux service (`127.0.0.1:27015` on Windows). One client at a time; a new client replaces the old one.

Every message is `u32 length | u8 type | payload`, where length counts type + payload.
All integers are big-endian. Timestamps are microseconds on the iPhone host clock.

| Type | Direction | Payload |
|---|---|---|
| 1 JSON | both | UTF-8 object with a `type` field |
| 2 video config | phone to laptop | `u8 codec (1 H.264, 2 HEVC) | u16 width | u16 height | avcC or hvcC` |
| 3 video frame | phone to laptop | `i64 pts | u8 flags (1 = keyframe) | NAL units, 4-byte length prefix` |
| 4 audio | phone to laptop | `i64 pts | u32 sample rate | u8 channels | s16 little-endian PCM` |

JSON from phone: `hello {version,name,cameras:[{id,name,position,formats:[{width,height,fps:[]}],manualFocus,focusPoint}]}`,
`pong {id,t}`, `error {message}`,
`focus {position}` (where the lens settled, 0 near to 1 far).

JSON from laptop: `start {camera,width,height,fps,codec,bitrate,rotation}`, `stop`, `keyframe`, `ping {id}`,
`focus {mode:auto}`, `focus {mode:point,x,y}` (0 to 1 in the sent picture), `focus {mode:manual,position?}`,
`recording {active}` (the iPhone turns its screen black while active).
