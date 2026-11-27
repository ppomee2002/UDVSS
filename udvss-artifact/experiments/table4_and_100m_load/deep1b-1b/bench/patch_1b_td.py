#!/usr/bin/env python3
"""Deep1B 1B support with --placement-mode training_derived, applied to
src/tools/ceph_vector_bench_native.cc of this repository.

1. --base may be a .fbin (u32 n, u32 dim, n*dim f32) as well as .fvecs;
   --base-offset R reads rows from R on, and a load stores row r as global
   row R + r.
2. The training sample is read by stride from the whole --base file, so every
   load chunk and every query run trains the same trees (TD_MODEL digest).
"""
import sys
p = sys.argv[1]
s = open(p).read()


def rep(a, b, n=1):
    global s
    assert s.count(a) == n, (a[:100], s.count(a))
    s = s.replace(a, b)


rep('  size_t base_limit = 0;\n', '''  size_t base_limit = 0;
  uint64_t base_offset = 0;
''')
rep('OPT_BASE_LIMIT,', 'OPT_BASE_LIMIT, OPT_BASE_OFFSET,')
rep('    {"base-limit", required_argument, nullptr, OPT_BASE_LIMIT},\n',
    '''    {"base-limit", required_argument, nullptr, OPT_BASE_LIMIT},
    {"base-offset", required_argument, nullptr, OPT_BASE_OFFSET},
''')
rep('    case OPT_BASE_LIMIT: PARSE_OPT(base_limit); break;\n',
    '''    case OPT_BASE_LIMIT: PARSE_OPT(base_limit); break;
    case OPT_BASE_OFFSET: PARSE_OPT(base_offset); break;
''')
rep('''std::optional<float_dataset_t> read_fvecs(
    const std::string& path, size_t limit, std::string *error)
{''', '''// Fixed-row-size view of a .fvecs (u32 dim + dim f32 per row) or a big-ann
// .fbin (u32 n, u32 dim header, then n*dim f32) file, for reading any row
// range without holding the file (1B rows = 384 GB).
struct vec_file_t {
  std::string path;
  bool fbin = false;
  uint32_t dim = 0;
  uint64_t rows = 0;
  uint64_t header = 0;    // bytes before row 0
  uint64_t row_bytes = 0; // bytes per row on disk
  int fd = -1;
  ~vec_file_t() { if (fd >= 0) ::close(fd); }
};

bool open_vec_file(const std::string& path, vec_file_t *f, std::string *error)
{
  f->path = path;
  f->fbin = path.size() > 5 && path.compare(path.size() - 5, 5, ".fbin") == 0;
  f->fd = ::open(path.c_str(), O_RDONLY);
  if (f->fd < 0) { *error = "cannot open " + path; return false; }
  struct stat st;
  if (::fstat(f->fd, &st) != 0) { *error = "cannot stat " + path; return false; }
  const uint64_t size = static_cast<uint64_t>(st.st_size);
  uint32_t hdr[2] = {0, 0};
  if (::pread(f->fd, hdr, f->fbin ? 8 : 4, 0) != (f->fbin ? 8 : 4)) {
    *error = "truncated header in " + path; return false;
  }
  f->dim = f->fbin ? hdr[1] : hdr[0];
  if (f->dim == 0 || f->dim > LIBRADOS_VECTOR_MAX_DIMENSION) {
    *error = "invalid dimension in " + path; return false;
  }
  f->header = f->fbin ? 8 : 0;
  f->row_bytes = (f->fbin ? 0 : 4) + uint64_t(f->dim) * sizeof(float);
  f->rows = (size - f->header) / f->row_bytes;
  if (f->fbin && f->rows < hdr[0]) {
    *error = "truncated fbin " + path; return false;
  }
  if (f->fbin) f->rows = hdr[0];
  return true;
}

// Rows [offset, offset + count) into out (dim floats each, contiguous).
bool read_vec_rows(const vec_file_t& f, uint64_t offset, uint64_t count,
                   float *out, std::string *error)
{
  constexpr uint64_t kBlock = 1 << 16;  // rows per pread
  std::vector<char> buf;
  for (uint64_t done = 0; done < count; ) {
    const uint64_t n = std::min(kBlock, count - done);
    const uint64_t bytes = n * f.row_bytes;
    buf.resize(bytes);
    uint64_t got = 0;
    const uint64_t pos = f.header + (offset + done) * f.row_bytes;
    while (got < bytes) {
      const ssize_t r = ::pread(f.fd, buf.data() + got, bytes - got, pos + got);
      if (r <= 0) { *error = "short read in " + f.path; return false; }
      got += static_cast<uint64_t>(r);
    }
    for (uint64_t i = 0; i < n; ++i) {
      const char *src = buf.data() + i * f.row_bytes + (f.fbin ? 0 : 4);
      std::memcpy(out + (done + i) * f.dim, src, f.dim * sizeof(float));
    }
    done += n;
  }
  return true;
}

// float_dataset_t of rows [offset, offset + limit) (limit 0 = to the end).
std::optional<float_dataset_t> read_base_rows(
    const std::string& path, uint64_t offset, uint64_t limit, std::string *error)
{
  vec_file_t f;
  if (!open_vec_file(path, &f, error)) return std::nullopt;
  if (offset >= f.rows) { *error = "--base-offset past the end of " + path; return std::nullopt; }
  const uint64_t count = limit == 0 ? f.rows - offset : std::min(limit, f.rows - offset);
  float_dataset_t data;
  data.dimension = f.dim;
  data.rows.assign(count, std::vector<float>(f.dim));
  constexpr uint64_t kPart = 1 << 20;
  std::vector<float> part;
  for (uint64_t done = 0; done < count; done += kPart) {
    const uint64_t n = std::min(kPart, count - done);
    part.resize(n * f.dim);
    if (!read_vec_rows(f, offset + done, n, part.data(), error)) return std::nullopt;
    for (uint64_t i = 0; i < n; ++i) {
      std::memcpy(data.rows[done + i].data(), part.data() + i * f.dim, f.dim * sizeof(float));
    }
  }
  return data;
}

// Up to sample_limit rows, strided over the whole file.
std::optional<float_dataset_t> read_training_rows(
    const std::string& path, uint64_t sample_limit, std::string *error)
{
  vec_file_t f;
  if (!open_vec_file(path, &f, error)) return std::nullopt;
  const uint64_t count = std::min(f.rows, std::max<uint64_t>(1, sample_limit));
  if (count == 0) { *error = "empty dataset " + path; return std::nullopt; }
  const uint64_t stride = std::max<uint64_t>(1, f.rows / count);
  float_dataset_t data;
  data.dimension = f.dim;
  data.rows.assign(count, std::vector<float>(f.dim));
  for (uint64_t i = 0; i < count; ++i) {
    if (!read_vec_rows(f, i * stride, 1, data.rows[i].data(), error)) return std::nullopt;
  }
  return data;
}

std::optional<float_dataset_t> read_fvecs(
    const std::string& path, size_t limit, std::string *error)
{''')
rep('#include <getopt.h>\n', '#include <getopt.h>\n#include <fcntl.h>\n#include <sys/stat.h>\n#include <unistd.h>\n')
rep('          req.key = vector_key(options, row);\n',
    '          req.key = vector_key(options, options.base_offset + row);\n')
rep('  auto base = read_fvecs(options.base_path, options.base_limit, &error);\n',
    '  auto base = read_base_rows(options.base_path, options.base_offset,\n'
    '                             options.base_limit, &error);\n')
rep('''  if (options.quantize == "int8") {
    options.quantize_scale = quantization_scale(*base);
  }
''', '''  std::optional<float_dataset_t> training;
  if (options.placement_mode == pg_lsh::placement_mode_training_derived) {
    training = read_training_rows(options.base_path, options.pivot_build_sample, &error);
    if (!training) {
      std::cerr << "error: " << error << '\\n';
      return 2;
    }
  }
  const float_dataset_t& training_base = training ? *training : *base;
  if (options.quantize == "int8") {
    options.quantize_scale = quantization_scale(training_base);
  }
''')
rep('requested_config(options, *base)', 'requested_config(options, training_base)', 3)
open(p, 'w').write(s)
