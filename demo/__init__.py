"""Record the UI processing real floor plans, and cut the recording to a shareable length.

Two steps, two processes, so a cut can be redone without spending the GPU again:

    python -m demo.record  ...   # drives the UI, writes <name>.webm and <name>.marks.json
    python -m demo.compose ...   # speeds up the wait, writes the MP4

Neither step touches the service or the pipeline: `record` is a browser
pointed at the UI, and `compose` reads only the files `record` wrote.
"""
