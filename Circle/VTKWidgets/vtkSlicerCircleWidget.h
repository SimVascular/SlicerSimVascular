/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkSlicerCircleWidget_h
#define __vtkSlicerCircleWidget_h

#include "vtkSlicerCircleModuleVTKWidgetsExport.h"

#include <vtkSlicerMarkupsWidget.h>

class vtkMRMLMarkupsCircleNode;

/// Widget for a Circle markup (2 control points: center, radius point). Placement
/// interaction (click to place each control point) is entirely generic, driven by
/// vtkMRMLMarkupsCircleNode::RequiredNumberOfControlPoints via the base class.
class VTK_SLICER_CIRCLE_MODULE_VTKWIDGETS_EXPORT vtkSlicerCircleWidget : public vtkSlicerMarkupsWidget
{
public:
  static vtkSlicerCircleWidget* New();
  vtkTypeMacro(vtkSlicerCircleWidget, vtkSlicerMarkupsWidget);

  void CreateDefaultRepresentation(vtkMRMLMarkupsDisplayNode* markupsDisplayNode, vtkMRMLAbstractViewNode* viewNode, vtkRenderer* renderer) override;

  /// Create instance of the markups widget
  virtual vtkSlicerMarkupsWidget* CreateInstance() const override;

  /// Places the control point, then, once the radius point (the last required
  /// control point) has been placed, captures the current view's plane normal
  /// (slice normal in 2D views, camera view-plane normal in 3D views) into the
  /// node's Normal, since the 2 control points alone don't determine the circle's
  /// 3D orientation.
  bool PlacePoint(vtkMRMLInteractionEventData* eventData) override;

  /// While the radius point is being live-previewed (mouse moved but not yet
  /// clicked to confirm), keeps capturing the current view's plane normal on every
  /// move, so the 3D representation's orientation tracks live instead of only
  /// snapping to the right plane once PlacePoint() fires on the final click.
  bool ProcessMouseMove(vtkMRMLInteractionEventData* eventData) override;

protected:
  vtkSlicerCircleWidget();
  ~vtkSlicerCircleWidget() override;

  /// Captures the current view's plane normal (slice normal in 2D views, camera
  /// view-plane normal in 3D views) into circleNode's Normal.
  void CaptureNormalFromCurrentView(vtkMRMLMarkupsCircleNode* circleNode);

private:
  vtkSlicerCircleWidget(const vtkSlicerCircleWidget&) = delete;
  void operator=(const vtkSlicerCircleWidget) = delete;
};

#endif
