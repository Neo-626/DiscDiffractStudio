"""dvdgrating: model of the DVD recording channel (scrambler, ECC, EFMPlus) plus
tools to synthesise along-track diffraction gratings out of user data.

Physical constants used throughout:
  CHANNEL_BIT_NM   nominal DVD channel bit length (133.3 nm)
  BITS_PER_SECTOR  38688 channel bits per recorded sector (26 sync frames x 1488)
"""

CHANNEL_BIT_NM = 133.3
BITS_PER_SYNC_FRAME = 1488
SYNC_FRAMES_PER_SECTOR = 26
BITS_PER_SECTOR = BITS_PER_SYNC_FRAME * SYNC_FRAMES_PER_SECTOR  # 38688
SECTOR_TRACK_MM = BITS_PER_SECTOR * CHANNEL_BIT_NM * 1e-6        # ~5.157 mm of track per sector
