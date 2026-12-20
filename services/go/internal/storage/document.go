package storage

import (
	"archive/zip"
	"bytes"
	"encoding/binary"
	"encoding/xml"
	"errors"
	"io"
	"io/fs"
	"strings"
	"unicode/utf8"

	"golang.org/x/text/cases"
)

var ErrDocument = errors.New("unsupported document")

const (
	maxMembers  = 4096
	maxUnpacked = 96 << 20
	maxManifest = 1 << 20
	typesNS     = "http://schemas.openxmlformats.org/package/2006/content-types"
	relsNS      = "http://schemas.openxmlformats.org/package/2006/relationships"
	docType     = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
	docRel      = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
)

func checkDocument(src io.ReaderAt, size int64, format string) error {
	header := "%PDF-"
	if format == "docx" {
		header = "PK\x03\x04"
	} else if format != "pdf" {
		return ErrDocument
	}
	first := make([]byte, len(header))
	if _, err := src.ReadAt(first, 0); err != nil || size <= int64(len(first)) || string(first) != header {
		return ErrDocument
	}
	if format == "pdf" {
		return nil
	}
	if !boundedDirectory(src, size) {
		return ErrDocument
	}
	z, err := zip.NewReader(src, size)
	if err != nil || len(z.File) > maxMembers {
		return ErrDocument
	}
	var part, target string
	names, folded := make(map[string]bool), make(map[string]bool)
	fold := cases.Fold()
	left := uint64(maxUnpacked)
	for _, f := range z.File {
		name := f.Name
		lower := fold.String(name)
		if !utf8.ValidString(name) || !fs.ValidPath(strings.TrimSuffix(name, "/")) || strings.ContainsAny(name, ":\\\x00") ||
			folded[lower] || f.Flags&1 != 0 || f.Mode()&fs.ModeSymlink != 0 ||
			strings.HasSuffix(lower, "vbaproject.bin") || strings.HasSuffix(lower, "vbadata.xml") || f.UncompressedSize64 > left {
			return ErrDocument
		}
		left -= f.UncompressedSize64
		names[name] = true
		folded[lower] = true
		switch name {
		case "[Content_Types].xml":
			part, err = manifest(f, typesNS, "Types")
		case "_rels/.rels":
			target, err = manifest(f, relsNS, "Relationships")
		default:
			err = checkMember(f)
		}
		if err != nil {
			return ErrDocument
		}
	}
	if part == "" || part != target || !names[part] || strings.HasSuffix(part, "/") {
		return ErrDocument
	}
	return nil
}

// archive/zip allocates entries before returning a Reader. Bound central
// directory records first, even if a malicious end record underreports them.
// A DOCX within these limits does not need ZIP64 or a multi-disk archive.
func boundedDirectory(src io.ReaderAt, size int64) bool {
	tail := make([]byte, min(size, 65535+22))
	if _, err := src.ReadAt(tail, size-int64(len(tail))); err != nil {
		return false
	}
	i := bytes.LastIndex(tail, []byte("PK\x05\x06"))
	if i < 0 || i+22 > len(tail) {
		return false
	}
	end := tail[i:]
	u16 := binary.LittleEndian.Uint16
	u32 := binary.LittleEndian.Uint32
	count := int(u16(end[10:]))
	if u32(end[4:]) != 0 || count != int(u16(end[8:])) || count > maxMembers || len(end) != 22+int(u16(end[20:])) {
		return false
	}
	pos := int64(u32(end[16:]))
	stop := size - int64(len(end))
	if pos+int64(u32(end[12:])) != stop {
		return false
	}
	var header [46]byte
	for range count {
		if pos+46 > stop {
			return false
		}
		if _, err := src.ReadAt(header[:], pos); err != nil || string(header[:4]) != "PK\x01\x02" {
			return false
		}
		pos += 46 + int64(u16(header[28:])) + int64(u16(header[30:])) + int64(u16(header[32:]))
	}
	return pos == stop
}

func checkMember(f *zip.File) error {
	reader, err := f.Open()
	if err != nil {
		return err
	}
	defer reader.Close()
	n, err := io.Copy(io.Discard, io.LimitReader(reader, int64(f.UncompressedSize64)+1))
	if err != nil || uint64(n) != f.UncompressedSize64 {
		return ErrDocument
	}
	return nil
}

// Parse only the two OPC manifests. No external entity resolution or DTD.
func manifest(f *zip.File, ns, root string) (string, error) {
	if f.UncompressedSize64 > maxManifest {
		return "", ErrDocument
	}
	src, err := f.Open()
	if err != nil {
		return "", err
	}
	defer src.Close()
	d := xml.NewDecoder(io.LimitReader(src, maxManifest+1))
	var value string
	depth, roots, found := 0, 0, 0
	for {
		tok, err := d.Token()
		if err == io.EOF {
			break
		}
		if err != nil {
			return "", ErrDocument
		}
		switch v := tok.(type) {
		case xml.Directive:
			return "", ErrDocument
		case xml.CharData:
			if depth == 0 && len(bytes.TrimSpace(bytes.TrimPrefix(v, []byte{0xef, 0xbb, 0xbf}))) != 0 {
				return "", ErrDocument
			}
		case xml.StartElement:
			depth++
			if depth > 64 {
				return "", ErrDocument
			}
			if depth == 1 {
				roots++
				if v.Name.Space != ns || v.Name.Local != root {
					return "", ErrDocument
				}
			}
			if depth != 2 {
				continue
			}
			attrs := map[string]string{}
			for _, attr := range v.Attr {
				if attr.Name.Space != "" {
					continue
				}
				if _, exists := attrs[attr.Name.Local]; exists {
					return "", ErrDocument
				}
				attrs[attr.Name.Local] = attr.Value
			}
			content := strings.ToLower(attrs["ContentType"])
			if strings.Contains(content, "macroenabled") || strings.Contains(content, "vbaproject") || strings.Contains(content, "vbadata") {
				return "", ErrDocument
			}
			if v.Name.Space != ns {
				continue
			}
			if ns == typesNS && v.Name.Local == "Override" && attrs["ContentType"] == docType {
				found++
				value = attrs["PartName"]
			}
			if ns == relsNS && v.Name.Local == "Relationship" && attrs["Type"] == docRel {
				if mode, ok := attrs["TargetMode"]; ok && mode != "Internal" {
					return "", ErrDocument
				}
				found++
				value = attrs["Target"]
			}
		case xml.EndElement:
			depth--
		}
	}
	if found != 1 || roots != 1 || depth != 0 {
		return "", ErrDocument
	}
	return strings.TrimPrefix(value, "/"), nil
}
