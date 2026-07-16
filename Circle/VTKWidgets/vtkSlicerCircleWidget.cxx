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

#include "vtkSlicerCircleWidget.h"

// Circle MRML includes
#include "vtkMRMLMarkupsCircleNode.h"

// Circle VTKWidgets includes
#include "vtkSlicerCircleRepresentation2D.h"
#include "vtkSlicerCircleRepresentation3D.h"

// VTK includes
#include <vtkCamera.h>
#include <vtkMath.h>
#include <vtkMatrix4x4.h>
#include <vtkObjectFactory.h>
#include <vtkRenderer.h>

// MRML includes
#include <vtkMRMLInteractionEventData.h>
#include <vtkMRMLSliceNode.h>

//------------------------------------------------------------------------------
vtkStandardNewMacro(vtkSlicerCircleWidget);

//------------------------------------------------------------------------------
vtkSlicerCircleWidget::vtkSlicerCircleWidget() {}

//------------------------------------------------------------------------------
vtkSlicerCircleWidget::~vtkSlicerCircleWidget() = default;

//------------------------------------------------------------------------------
void vtkSlicerCircleWidget::CreateDefaultRepresentation(vtkMRMLMarkupsDisplayNode* markupsDisplayNode, vtkMRMLAbstractViewNode* viewNode, vtkRenderer* renderer)
{
  vtkSmartPointer<vtkSlicerMarkupsWidgetRepresentation> rep = nullptr;
  if (vtkMRMLSliceNode::SafeDownCast(viewNode))
  {
    rep = vtkSmartPointer<vtkSlicerCircleRepresentation2D>::New();
  }
  else
  {
    rep = vtkSmartPointer<vtkSlicerCircleRepresentation3D>::New();
  }
  this->SetRenderer(renderer);
  this->SetRepresentation(rep);
  rep->SetViewNode(viewNode);
  rep->SetMarkupsDisplayNode(markupsDisplayNode);
  rep->UpdateFromMRML(nullptr, 0); // full update
}

//------------------------------------------------------------------------------
vtkSlicerMarkupsWidget* vtkSlicerCircleWidget::CreateInstance() const
{
  vtkObject* ret = vtkObjectFactory::CreateInstance("vtkSlicerCircleWidget");
  if (ret)
  {
    return static_cast<vtkSlicerCircleWidget*>(ret);
  }

  vtkSlicerCircleWidget* result = new vtkSlicerCircleWidget;
#ifdef VTK_HAS_INITIALIZE_OBJECT_BASE
  result->InitializeObjectBase();
#endif
  return result;
}

//------------------------------------------------------------------------------
bool vtkSlicerCircleWidget::PlacePoint(vtkMRMLInteractionEventData* eventData)
{
  bool success = this->Superclass::PlacePoint(eventData);
  if (!success)
  {
    return false;
  }

  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(this->GetMarkupsNode());
  if (!circleNode || //
      circleNode->GetNumberOfDefinedControlPoints(true) != circleNode->GetRequiredNumberOfControlPoints())
  {
    // Not yet at the radius point (or not a Circle node): nothing to capture.
    return true;
  }

  this->CaptureNormalFromCurrentView(circleNode);
  return true;
}

//------------------------------------------------------------------------------
bool vtkSlicerCircleWidget::ProcessMouseMove(vtkMRMLInteractionEventData* eventData)
{
  bool processed = this->Superclass::ProcessMouseMove(eventData);

  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(this->GetMarkupsNode());
  if (circleNode && this->WidgetState == WidgetStateDefine && //
      circleNode->GetNumberOfControlPoints() == 2 && this->PreviewPointIndex == 1)
  {
    // The radius point is being live-previewed (not yet clicked to confirm): keep
    // the 3D orientation tracking the current view while the user drags, rather
    // than only snapping to it once PlacePoint() fires on the final click.
    this->CaptureNormalFromCurrentView(circleNode);
    processed = true;
  }

  return processed;
}

//------------------------------------------------------------------------------
void vtkSlicerCircleWidget::CaptureNormalFromCurrentView(vtkMRMLMarkupsCircleNode* circleNode)
{
  double normal_World[3] = { 0.0, 0.0, 1.0 };

  vtkMRMLSliceNode* sliceNode = this->WidgetRep ? vtkMRMLSliceNode::SafeDownCast(this->WidgetRep->GetViewNode()) : nullptr;
  if (sliceNode)
  {
    vtkMatrix4x4* sliceToRAS = sliceNode->GetSliceToRAS();
    normal_World[0] = sliceToRAS->GetElement(0, 2);
    normal_World[1] = sliceToRAS->GetElement(1, 2);
    normal_World[2] = sliceToRAS->GetElement(2, 2);
    vtkMath::Normalize(normal_World);
  }
  else if (this->Renderer && this->Renderer->GetActiveCamera())
  {
    this->Renderer->GetActiveCamera()->GetViewPlaneNormal(normal_World);
  }

  circleNode->SetNormalWorld(normal_World);
}
