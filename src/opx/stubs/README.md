Stand-in images for `my_company` and `my_preload`: an empty EROFS and an empty ext4, AVB footers
included. OPlus phones have both partitions in super, but full OTA payloads leave them out, so a super
rebuilt from a payload's layout would otherwise lose them (the stock fstab then fails to mount the
overlays over /product, and the camera can't load its libraries).

Taken unchanged from LibreFastbootFirmwareFlasher (GPL-3.0, mrFrok), lib/assets/stubs, which has them
from the factory image set. FastbootFirmwareFlasher ships the same images.
