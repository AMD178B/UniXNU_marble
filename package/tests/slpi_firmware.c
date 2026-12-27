/* Validate a local stock image using the exact placement helpers used by the driver. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "QcomMdt.h"
static int readbytes(void *ctx, uint64_t pos, void *to, size_t len) {
    FILE *file = ctx;
    return fseek(file, (long)pos, SEEK_SET) || fread(to, 1, len, file) != len;
}
int main(int argc, char **argv) {
    assert(argc == 3 || (argc == 4 && !strcmp(argv[3], "adsp")));
    const int adsp = argc == 4;
    /* ADSP is relocatable. Its stock ELF load addresses differ from the board region. */
    const uint64_t base = adsp ? 0x9fd00000 : 0x88000000;
    const uint64_t span = adsp ? 0x3100000 : 0x1900000;
    const uint64_t orig = adsp ? 0x86300000 : 0x88000000;
    FILE *file = fopen(argv[1], "rb"), *metadata = fopen(argv[2], "rb");
    assert(file && metadata && !fseek(file, 0, SEEK_END));
    long length = ftell(file);
    QcomMdtImage m = {0};
    assert(length > 0 && qcom_mdt_parse(&m, length, readbytes, file)==0);
    assert(m.relocatable && m.min_address == orig && m.max_address == orig + span);
    assert(qcom_mdt_span(&m)==span);
    uint64_t n = qcom_mdt_metadata_size(&m);
    assert(n && n < 65536);
    uint8_t *buf = malloc(n), *stock = malloc(n);
    assert(buf && stock && !qcom_mdt_metadata(&m, readbytes, file, buf, n));
    assert(fread(stock,1,n,metadata)==n && fgetc(metadata)==EOF && !memcmp(buf,stock,n));
    free(buf); free(stock);
    unsigned placed=0;
    for (unsigned i=0; i<m.count; ++i) {
        if (!m.segment[i].load) continue;
        uint64_t at;
        assert(!qcom_mdt_place(&m, i, base, span, &at));
        assert(at+orig == m.segment[i].address);
        assert(qcom_mdt_place(&m, i, base, at+m.segment[i].memory_size-1, &at)==QcomMdtOutside);
        placed++;
    }
    assert(placed == (adsp ? 25u : 22u));
    printf("PASS %s stock metadata comparison, %u segment placements and end bounds\n", adsp ? "ADSP" : "SLPI", placed);
    fclose(metadata); fclose(file); return 0;
}
