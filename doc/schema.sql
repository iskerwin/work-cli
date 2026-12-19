-- 编号都是随机 ID，所以一次操作的各步可以先算好再一起写入；金额是元的十进制文字，不用浮点
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
-- 档案：一份报价、合同或其他文件；修订还是同一份档案、同一个编号
CREATE TABLE archive(id TEXT PRIMARY KEY, no TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, company TEXT NOT NULL DEFAULT '', title TEXT NOT NULL,
  project TEXT NOT NULL DEFAULT '', folder TEXT NOT NULL DEFAULT '', party TEXT NOT NULL DEFAULT '', party_name TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
  amount TEXT NOT NULL DEFAULT '', date TEXT NOT NULL, due TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', data TEXT NOT NULL DEFAULT '{}',
  created TEXT NOT NULL, updated TEXT NOT NULL) STRICT;
CREATE UNIQUE INDEX archive_no ON archive(company, kind, no) WHERE no<>'';
CREATE INDEX archive_project ON archive(project);
-- 版本：data 是当时的完整内容（含内部成本，只在本机）
CREATE TABLE version(id TEXT PRIMARY KEY, archive TEXT NOT NULL REFERENCES archive(id), n INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '',
  data TEXT NOT NULL DEFAULT '{}', created TEXT NOT NULL, UNIQUE(archive, n)) STRICT;
-- 文件：role 是 草稿、内部、定稿、签署件、附件、原件
CREATE TABLE file(id TEXT PRIMARY KEY, archive TEXT NOT NULL REFERENCES archive(id), n INTEGER NOT NULL, role TEXT NOT NULL, path TEXT NOT NULL,
  sha256 TEXT NOT NULL, created TEXT NOT NULL) STRICT;
CREATE INDEX file_hash ON file(sha256);
CREATE TABLE link(id TEXT PRIMARY KEY, a TEXT NOT NULL REFERENCES archive(id), b TEXT NOT NULL REFERENCES archive(id), kind TEXT NOT NULL, UNIQUE(a, b, kind)) STRICT;
CREATE TABLE counter(id TEXT PRIMARY KEY, n INTEGER NOT NULL) STRICT;
-- 进价历史：来自内部底价和导入的供应商报价
CREATE TABLE price(id TEXT PRIMARY KEY, name TEXT NOT NULL, brand TEXT NOT NULL DEFAULT '', spec TEXT NOT NULL DEFAULT '', unit TEXT NOT NULL DEFAULT '',
  price TEXT NOT NULL, tax TEXT NOT NULL DEFAULT '', supplier TEXT NOT NULL DEFAULT '', date TEXT NOT NULL, source TEXT NOT NULL DEFAULT '') STRICT;
CREATE INDEX price_name ON price(name);
CREATE TABLE bundle(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, data TEXT NOT NULL) STRICT;
