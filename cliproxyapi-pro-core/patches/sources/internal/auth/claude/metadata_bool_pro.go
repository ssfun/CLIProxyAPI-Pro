package claude

// ReadMetadataBool reads a boolean entry under the shared metadata lock.
func ReadMetadataBool(metadata *map[string]any, key string) bool {
	if metadata == nil {
		return false
	}
	claudeDevicePoolMu.Lock()
	defer claudeDevicePoolMu.Unlock()
	value, _ := (*metadata)[key].(bool)
	return value
}
