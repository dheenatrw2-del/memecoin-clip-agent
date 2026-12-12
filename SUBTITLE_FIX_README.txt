SUBTITLE SAFETY — V1.3.2

Before rendering, the program now asks you to choose the state of the ORIGINAL VIDEO PICTURE:

1. Subtitles are permanently visible in the picture: keep them and skip new burned-in captions.
2. There are no visible subtitles: add our styled captions.
3. Not sure: skip new captions to avoid a duplicate layer.

Pressing Enter selects option 3 (safe mode). This is intentional. It is better to skip new captions than to accidentally put a second subtitle layer over captions already in the original video.

A selectable CC/subtitle stream is different from hardcoded text. FFprobe can detect selectable streams, and this renderer does not copy them into the output. If the picture itself has no visible text, choose option 2 to generate captions.

The program does not erase subtitles permanently embedded in the picture. Obtain a clean source video if you want to fully restyle those captions; automatic removal can damage the image.

V1.3.2 also adds a short pre-roll/post-roll, video/audio fades, and cleaner outlined caption styling for sources that need newly generated captions.
