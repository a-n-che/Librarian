-- Read only the media already supplied by a Pandoc reader. In particular,
-- do not let --extract-media fetch arbitrary URLs or local files from a document.
local extensions = {
  ['image/png']='png', ['image/jpeg']='jpg', ['image/gif']='gif',
  ['image/webp']='webp', ['image/bmp']='bmp', ['image/tiff']='tif',
  ['image/jp2']='jp2',
}
local saved = {}
local sequence = 0

function Image(image)
  if saved[image.src] then
    image.src = saved[image.src]
    return image
  end
  local mime, contents = pandoc.mediabag.lookup(image.src)
  local extension = extensions[mime]
  if extension and contents then
    sequence = sequence + 1
    local dest = string.format('images/figure-%05d.%s', sequence, extension)
    local output = assert(io.open(dest, 'wb'))
    assert(output:write(contents))
    assert(output:close())
    saved[image.src] = dest
    image.src = dest
    return image
  end
  -- The renderer will replace the unresolved image with its alternative text.
  local marker = assert(io.open('missing-images.log', 'a'))
  marker:write('missing\n')
  marker:close()
  image.src = 'images/unavailable'
  return image
end
