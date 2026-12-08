# «storage» service: rclone plus the mount and health scripts (docs/spec/drive-storage.md).
FROM rclone/rclone:1.69.1
COPY docker/storage-mount.sh docker/storage-health.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/storage-mount.sh /usr/local/bin/storage-health.sh
ENTRYPOINT ["/usr/local/bin/storage-mount.sh"]
