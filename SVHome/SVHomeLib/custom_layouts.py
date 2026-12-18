"""Shared custom Slicer view layouts used by multiple SimVascular modules."""

# Red and Yellow slice views stacked on the left, 3D view on the right --
# used by SVSegmentation and SVPathPlanning to reformat/reslice a path.
RESLICE_LAYOUT_ID = 503  # arbitrary id >= 100
RESLICE_LAYOUT_XML = """
<layout type="horizontal">
 <item>
  <layout type="vertical">
   <item>
    <view class="vtkMRMLSliceNode" singletontag="Red">
    </view>
   </item>
   <item>
    <view class="vtkMRMLSliceNode" singletontag="Yellow">
    </view>
   </item>
  </layout>
 </item>
 <item>
  <view class="vtkMRMLViewNode" singletontag="1">
  </view>
 </item>
</layout>
"""
