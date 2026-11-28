"""Writing pictures the C' way.

The ordinary way gives every spiral turn of a picture to one view; neighbouring views lit and dark on the same turns
make horizontal lines. Here every stretch of track carries all views at once, each a grating that sends the lamp's
light into its own eye position, and the bytes are searched (Viterbi, on the graphics card) among those the recorder
reproduces exactly. Done after the image is written the ordinary way: post.rewrite() searches the sync frames that cross
such a picture again. Needs a CUDA graphics card (gpu.card())."""
