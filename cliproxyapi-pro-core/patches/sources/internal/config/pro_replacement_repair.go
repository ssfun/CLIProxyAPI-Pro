package config

import (
	"bytes"
	"io"
	"strings"

	"gopkg.in/yaml.v3"
)

// ReplacementRepairBaseline builds a transient baseline for a whole-list
// replacement or deletion. Never persist it directly. The caller must run the
// normal projection, validation and CAS against the original disk snapshot.
func ReplacementRepairBaseline(data []byte) []byte {
	decoder := yaml.NewDecoder(bytes.NewReader(data))
	var doc, second yaml.Node
	if decoder.Decode(&doc) != nil || len(doc.Content) != 1 ||
		validateConfigAnchors(&doc, make(map[string]*yaml.Node)) != nil ||
		validateConfigAliasGraph(&doc) != nil {
		return nil
	}
	root := doc.Content[0]
	rules := yamlPath(root, "requests.payload.replace")
	if rules == nil || rules.Kind != yaml.SequenceNode {
		return nil
	}
	broken := false
	external := make(map[*yaml.Node]bool)
	for _, rule := range rules.Content {
		entries := yamlPath(rule, "replacements")
		if entries == nil {
			continue
		}
		list := derefConfigNode(entries)
		items := []*yaml.Node{entries}
		if list.Kind == yaml.SequenceNode {
			items = list.Content
		}
		for _, item := range items {
			entry := derefConfigNode(item)
			if entry.Kind != yaml.MappingNode {
				continue
			}
			for i := 0; i < len(entry.Content); i += 2 {
				if derefConfigNode(entry.Content[i]).Kind == yaml.ScalarNode {
					continue
				}
				broken = true
				if entries.Kind == yaml.AliasNode {
					external[list] = true
				}
				if item.Kind == yaml.AliasNode {
					external[entry] = true
				}
			}
		}
	}
	if !broken {
		return nil
	}
	// Keep the path present for DELETE. It must not be a source for other aliases.
	*rules = yaml.Node{Kind: yaml.SequenceNode, Tag: "!!seq"}
	if len(external) != 0 {
		// Archive only standalone, unknown definitions that supplied these
		// operands. A shared reference remaining below will fail validation.
		allowed := v8AllowedRoots()
		for _, paths := range [][]configPath{v8Paths, v8Aliases, v8StructPaths} {
			for _, path := range paths {
				name, _, _ := strings.Cut(path.old, ".")
				allowed[name] = true
			}
		}
		for i := 0; i < len(root.Content); i += 2 {
			if !external[root.Content[i+1]] {
				allowed[root.Content[i].Value] = true
			}
		}
		if _, err := commentUnknownV8Fields(root, root, allowed, ""); err != nil {
			return nil
		}
	}
	if validateConfigAnchors(&doc, make(map[string]*yaml.Node)) != nil || validateConfigYAMLShape(&doc) != nil {
		return nil
	}
	// Locate the original suffix. The normal projection revalidates every
	// document, including the byte-for-byte suffix, before applying edits.
	docs := []*yaml.Node{&doc}
	if err := decoder.Decode(&second); err == nil {
		docs = append(docs, &second)
	} else if err != io.EOF {
		return nil
	}
	out, err := encodeConfigDocument(&doc, data, docs)
	if err != nil {
		return nil
	}
	return out
}
