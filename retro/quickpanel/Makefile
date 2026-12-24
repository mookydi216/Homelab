F=-O2 -Wall -Wextra -Wno-misleading-indentation -Wno-format-truncation -std=gnu11 -D_GNU_SOURCE
build: hw.c screen.c pad.c act.c page.c main.c ui.c lock.c lock.h qp.h ui.h conf.h icons.h stb_truetype.h
	mkdir -p build/lib/aarch64-linux-gnu build/lib/arm-linux-gnueabihf
	$(CC) $(F) -I/usr/include/libdrm hw.c screen.c pad.c clip.c page.c main.c ui.c -o build/qp -ldrm -lm -lpthread
	$(CC) -O2 -D_GNU_SOURCE -shared -fPIC -s lock.c -o build/lib/aarch64-linux-gnu/quicklock.so -ldl
	arm-linux-gnueabihf-gcc -O2 -D_GNU_SOURCE -shared -fPIC -s lock.c -o build/lib/arm-linux-gnueabihf/quicklock.so -ldl
.PHONY: build
