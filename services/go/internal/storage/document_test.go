package storage

import (
	"archive/zip"
	"bytes"
	"encoding/binary"
	"strings"
	"testing"
)

func sample(parts, rels, name string) []byte {
	var buf bytes.Buffer
	w := zip.NewWriter(&buf)
	for _, e := range [][2]string{{"[Content_Types].xml", parts}, {"_rels/.rels", rels}, {"word/document.xml", "<doc/>"}, {name, "test"}} {
		f, _ := w.Create(e[0])
		_, _ = f.Write([]byte(e[1]))
	}
	_ = w.Close()
	return buf.Bytes()
}

func TestFileStructure(t *testing.T) {
	parts := `<Types xmlns="` + typesNS + `"><Override PartName="/word/document.xml" ContentType="` + docType + `"/></Types>`
	rels := `<Relationships xmlns="` + relsNS + `"><Relationship Type="` + docRel + `" Target="word/document.xml"/></Relationships>`
	for _, tc := range []struct {
		parts, rels, file string
		valid             bool
	}{
		{parts, rels, "word/header.xml", true},
		{parts, rels, "WORD/DOCUMENT.XML", false},
		{parts, rels, "word/../x", false},
		{parts, rels, "/file", false},
		{parts, rels, "C:temp", false},
		{parts, rels, "a\\b.xml", false},
		{parts, rels, "VbAProject.bin", false},
		{parts, rels, "word/VBADATA.XML", false},
		{strings.ReplaceAll(parts, docType, "macroEnabled"), rels, "extra", false},
		{strings.ReplaceAll(parts, "</Types>", `<Default ContentType="x-vbaProject"/></Types>`), rels, "extra", false},
		{strings.ReplaceAll(parts, typesNS, "other"), rels, "extra", false},
		{"<!DOCTYPE Types>" + parts, rels, "extra", false},
		{strings.Repeat(" ", maxManifest) + parts, rels, "extra", false},
		{parts, strings.ReplaceAll(rels, " Target=", ` TargetMode="External" Target=`), "extra", false},
		{parts, strings.ReplaceAll(rels, "word/document.xml", "absent"), "extra", false},
	} {
		data := sample(tc.parts, tc.rels, tc.file)
		if (checkDocument(bytes.NewReader(data), int64(len(data)), "docx") == nil) != tc.valid {
			t.Errorf("unexpected result for %s, length %d", tc.file, len(data))
		}
	}
	for _, f := range []func([]byte){
		func(b []byte) { i := bytes.Index(b, []byte("PK\x01\x02")); b[i+8] |= 1 },
		func(b []byte) {
			i := bytes.Index(b, []byte("PK\x01\x02"))
			binary.LittleEndian.PutUint32(b[i+24:], maxUnpacked+1)
		},
		func(b []byte) { binary.LittleEndian.PutUint16(b[len(b)-12:], maxMembers+1) },
		func(b []byte) { b[0] = 0 },
	} {
		b := sample(parts, rels, "other")
		f(b)
		if checkDocument(bytes.NewReader(b), int64(len(b)), "docx") == nil {
			t.Fatal("invalid package")
		}
	}
	for _, data := range []string{"%PDF-", "badpdf", "PK\x03\x04x"} {
		if checkDocument(strings.NewReader(data), int64(len(data)), "pdf") == nil {
			t.Fatal("bad pdf")
		}
	}
}
