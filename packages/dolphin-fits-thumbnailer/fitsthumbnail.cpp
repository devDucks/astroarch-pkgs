// KIO thumbnailer for FITS images (KDE Frameworks 6)
#include <KIO/ThumbnailCreator>
#include <KPluginFactory>
#include <QFile>
#include <QImage>
#include <fitsio.h>
#include <algorithm>
#include <cmath>
#include <vector>

namespace {

// Midtones transfer function
float mtf(float m, float x)
{
    if (x <= 0.f) return 0.f;
    if (x >= 1.f) return 1.f;
    return (m - 1.f) * x / ((2.f * m - 1.f) * x - m);
}

float medianOf(std::vector<float> v)
{
    auto mid = v.begin() + v.size() / 2;
    std::nth_element(v.begin(), mid, v.end());
    return *mid;
}

// Normalize to [0,1], then auto-stretch linear data
void stretch(std::vector<float> &p, float lo, float hi)
{
    const float range = hi > lo ? hi - lo : 1.f;
    for (float &v : p)
        v = std::isfinite(v) ? std::clamp((v - lo) / range, 0.f, 1.f) : 0.f;

    const float med = medianOf(p);
    if (med > 0.2f) return; // already stretched

    std::vector<float> dev(p.size());
    for (size_t i = 0; i < p.size(); ++i)
        dev[i] = std::fabs(p[i] - med);
    const float shadows = std::max(0.f, med - 2.8f * 1.4826f * medianOf(std::move(dev)));
    const float scale = std::max(1e-6f, 1.f - shadows);
    const float m = mtf(0.25f, (med - shadows) / scale);
    for (float &v : p) {
        const float x = std::max(0.f, (v - shadows) / scale);
        v = (m > 0.f) ? mtf(m, x) : x;
    }
}

QImage render(fitsfile *f, int maxSide)
{
    int status = 0, hduCount = 0, type = 0, naxis = 0, bitpix = 0;
    long dim[3] = {0, 0, 1};

    // Find the first HDU holding an image (may not be the primary one)
    fits_get_num_hdus(f, &hduCount, &status);
    bool found = false;
    for (int i = 1; i <= hduCount && !found; ++i) {
        status = 0;
        fits_movabs_hdu(f, i, &type, &status);
        fits_get_img_param(f, 3, &bitpix, &naxis, dim, &status);
        found = !status && naxis >= 2 && dim[0] > 1 && dim[1] > 1;
    }
    if (!found) return {};

    const long width = dim[0], height = dim[1];
    const bool cube = naxis == 3 && dim[2] == 3;

    auto readKey = [f](const char *name) {
        char value[FLEN_VALUE] = "";
        int st = 0;
        fits_read_key(f, TSTRING, name, value, nullptr, &st);
        return st ? QByteArray() : QByteArray(value).trimmed().toUpper();
    };
    const QByteArray bayer = readKey("BAYERPAT");
    const bool mosaic = naxis == 2 && (bayer == "RGGB" || bayer == "BGGR"
                                       || bayer == "GRBG" || bayer == "GBRG");
    const bool bottomUp = readKey("ROWORDER") == "BOTTOM-UP";

    int xoff = 0, yoff = 0, st = 0;
    fits_read_key(f, TINT, "XBAYROFF", &xoff, nullptr, &st);
    st = 0;
    fits_read_key(f, TINT, "YBAYROFF", &yoff, nullptr, &st);

    const long cell = mosaic ? 2 : 1;
    const long longest = std::max(width, height) / cell;
    const long step = std::max(1L, (longest + maxSide - 1) / maxSide);
    const long outW = width / cell / step, outH = height / cell / step;
    if (outW < 1 || outH < 1) return {};

    const int channels = (cube || mosaic) ? 3 : 1;
    std::vector<float> plane[3];
    for (int c = 0; c < channels; ++c)
        plane[c].assign(outW * outH, 0.f);

    // Only the sampled rows are read from disk
    std::vector<float> row0(width), row1(width);
    float nul = 0.f;
    auto readRow = [&](long y, long z, std::vector<float> &dst) {
        long first[3] = {1, y + 1, z + 1};
        status = 0;
        fits_read_pix(f, TFLOAT, first, width, &nul, dst.data(), nullptr, &status);
        return status == 0;
    };

    for (long y = 0; y < outH; ++y) {
        const long sy = y * step * cell;
        const long o = y * outW;
        if (mosaic) {
            if (!readRow(sy, 0, row0) || !readRow(sy + 1, 0, row1)) return {};
            for (long x = 0; x < outW; ++x) {
                const long sx = x * step * cell;
                float green = 0.f;
                for (int dy = 0; dy < 2; ++dy) {
                    for (int dx = 0; dx < 2; ++dx) {
                        const float v = (dy ? row1 : row0)[sx + dx];
                        const char col = bayer[((dy + yoff) & 1) * 2 + ((dx + xoff) & 1)];
                        if (col == 'R') plane[0][o + x] = v;
                        else if (col == 'B') plane[2][o + x] = v;
                        else green += v / 2.f;
                    }
                }
                plane[1][o + x] = green;
            }
        } else {
            for (int c = 0; c < channels; ++c) {
                if (!readRow(sy, c, row0)) return {};
                for (long x = 0; x < outW; ++x)
                    plane[c][o + x] = row0[x * step];
            }
        }
    }

    // Color cubes share one range; OSC mosaics are stretched per channel
    float lo[3], hi[3];
    for (int c = 0; c < channels; ++c) {
        lo[c] = INFINITY;
        hi[c] = -INFINITY;
        for (float v : plane[c]) {
            if (!std::isfinite(v)) continue;
            lo[c] = std::min(lo[c], v);
            hi[c] = std::max(hi[c], v);
        }
    }
    for (int c = 0; c < channels; ++c) {
        if (cube)
            stretch(plane[c], std::min({lo[0], lo[1], lo[2]}), std::max({hi[0], hi[1], hi[2]}));
        else
            stretch(plane[c], lo[c], hi[c]);
    }

    QImage img(outW, outH, QImage::Format_RGB32);
    for (long y = 0; y < outH; ++y) {
        auto *line = reinterpret_cast<QRgb *>(img.scanLine(bottomUp ? outH - 1 - y : y));
        for (long x = 0; x < outW; ++x) {
            auto px = [&](int c) {
                return int(plane[channels == 3 ? c : 0][y * outW + x] * 255.f + 0.5f);
            };
            line[x] = qRgb(px(0), px(1), px(2));
        }
    }
    return img;
}

} // namespace

class FitsThumbnailer : public KIO::ThumbnailCreator
{
    Q_OBJECT
public:
    FitsThumbnailer(QObject *parent, const QVariantList &args)
        : KIO::ThumbnailCreator(parent, args)
    {
    }

    KIO::ThumbnailResult create(const KIO::ThumbnailRequest &request) override
    {
        fitsfile *f = nullptr;
        int status = 0;
        // diskfile: do not interpret [] or () in file names
        const QByteArray path = QFile::encodeName(request.url().toLocalFile());
        if (fits_open_diskfile(&f, path.constData(), READONLY, &status))
            return KIO::ThumbnailResult::fail();

        const QSize target = request.targetSize();
        const int side = std::max({target.width(), target.height(), 128});
        QImage img = render(f, side * 2); // oversample, then smooth down
        status = 0;
        fits_close_file(f, &status);

        if (img.isNull())
            return KIO::ThumbnailResult::fail();
        return KIO::ThumbnailResult::pass(
            img.scaled(side, side, Qt::KeepAspectRatio, Qt::SmoothTransformation));
    }
};

K_PLUGIN_CLASS_WITH_JSON(FitsThumbnailer, "fitsthumbnail.json")

#include "fitsthumbnail.moc"
